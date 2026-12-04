"""Reusable prepare / approve / execute lifecycle, persisted in an owned chat.

Actions are immutable proposals stored with the assistant turn. A separate
user-authorized endpoint claims a proposal before any external write. Existing
account advisory locks serialize all operations across backend processes.
"""
from datetime import datetime, timedelta, timezone
from backend.source.service.actions.email import plan_email, EmailDraft, recipient_from_text
from backend.source.service.integrations.providers.google_mail import send_mail, DeliveryError
from backend.source.service.integrations.service import IntegrationError
from backend.source.service.integrations.contracts import ProviderFailure
from backend.source.service.integrations.credentials import CredentialError
from backend.source.service.integrations.access import action


class ActionError(Exception):
    pass


class ActionService:
    def __init__(self, integrations, user_id):
        self.integrations = integrations
        self.user_id = user_id

    def prepare_email(self, system, text, *, references=None):
        """Draft after the sending account is authorized; no external write."""
        payload = {'external_request': 'gmail'}
        from backend.source.service.actions.email import explicit_email_request
        from backend.source.service.conversation.references import ReferenceContext, addresses
        context = references or ReferenceContext()
        explicit_recipient = recipient_from_text(text)
        recipient = explicit_recipient
        if not recipient and not addresses(text) and explicit_email_request(text, contextual=True):
            recipient = context.resolve_contact(text)
        if not recipient:
            return 'Which email address should I send this message to?', payload
        if not explicit_recipient:
            payload['context_message_ids'] = list(context.message_ids)
        # Preserve only the validated contact and provenance while the user
        # connects. It is not permission to send and cannot bypass approval.
        payload['action_context'] = {'recipient': recipient}
        if not self.integrations or not self.user_id:
            return 'Connect Gmail before preparing an email.', payload
        try:
            listing = self.integrations.list(self.user_id)
            entry = next((i for i in listing if i['id'] == 'gmail'), {})
            if not entry.get('available'):
                payload['connection_action'] = action('gmail', 'unavailable', 'gmail', capability='send', operation='send_email')
                return 'Gmail is not available in this workspace yet.', payload
            if entry.get('status') != 'connected' or not entry.get('can_send'):
                kind = 'connect' if entry.get('status') == 'not_connected' else 'reconnect'
                payload['connection_action'] = action('gmail', kind, 'gmail', capability='send', operation='send_email')
                return 'Allow Gmail to send emails you approve. I will show you the draft before sending anything.', payload
            row, _ = self.integrations.token(self.user_id, 'gmail', capability='send')
        except (IntegrationError, ProviderFailure, CredentialError) as exc:
            print('[HUSH ACTION] authorization_unavailable', type(exc).__name__, flush=True)
            payload['connection_action'] = action('gmail', 'reconnect', 'gmail', capability='send', operation='send_email')
            return 'Reconnect Gmail to prepare this email. Nothing was sent.', payload
        draft, error = plan_email(system, text, resolved_recipient=recipient)
        if error:
            return error, payload
        payload['action'] = {'type': 'send_email', 'status': 'pending',
                             'connection_id': str(row['id']), 'external_id': str(row['external_id']),
                             'sender': row['account_name'], 'draft': draft,
                             'expires_at': (datetime.now(timezone.utc) + timedelta(minutes=15)).isoformat()}
        return 'Here is your email. Review it and confirm when you are ready to send.', payload

    def decide(self, chats, cid, message_id, decision):
        if decision not in ('approve', 'cancel'):
            raise ActionError('Unsupported action.')
        message = chats.action_message(cid, message_id)
        proposal = (message or {}).get('payload', {}).get('action')
        if not isinstance(proposal, dict) or proposal.get('type') != 'send_email':
            raise ActionError('This email request is no longer available.')
        if proposal.get('status') != 'pending':
            # Replays return the receipt, including UNKNOWN; never send again.
            return message
        if decision == 'cancel':
            return self._transition(chats, cid, message_id, 'pending', 'cancelled', 'Email cancelled. Nothing was sent.')
        if not chats.is_latest(cid, message_id):
            raise ActionError('This email request is no longer current. Ask me to prepare it again.')
        try:
            expired = datetime.fromisoformat(proposal['expires_at']) <= datetime.now(timezone.utc)
        except (ValueError, KeyError, TypeError):
            expired = True
        if expired:
            return self._transition(chats, cid, message_id, 'pending', 'expired', 'This draft expired. Ask me to prepare it again.')
        try:
            draft = EmailDraft.model_validate(proposal['draft']).checked()
            row, token = self.integrations.token(self.user_id, 'gmail', capability='send')
            if (str(row['id']) != proposal['connection_id'] or str(row['external_id']) != proposal['external_id']
                    or row['account_name'] != proposal['sender']):
                raise IntegrationError('The connected sending account changed.')
        except (IntegrationError, ProviderFailure, CredentialError, ValueError, KeyError, TypeError):
            return self._transition(chats, cid, message_id, 'pending', 'failed', 'The sending account or draft is no longer valid. Reconnect Gmail or prepare a new email. Nothing was sent.')
        # Commit the claim BEFORE the network operation. The SQL conditional
        # transition remains safe even if an account advisory lock is bypassed.
        claimed = chats.transition_action(cid, message_id, 'pending', 'executing',
                                          'Sending your email…', latest=True)
        if not claimed:
            return chats.action_message(cid, message_id)
        print('[HUSH ACTION] executing', {'type': 'send_email'}, flush=True)
        try:
            receipt = send_mail(token, row['account_name'], draft)
        except DeliveryError as exc:
            return self._transition(chats, cid, message_id, 'executing', exc.status, str(exc))
        except Exception as exc:
            print('[HUSH ACTION] delivery_unconfirmed', type(exc).__name__, flush=True)
            return self._transition(chats, cid, message_id, 'executing', 'unknown', 'Delivery could not be confirmed. Check Gmail Sent before sending again.')
        return self._transition(chats, cid, message_id, 'executing', 'sent', 'Your email was sent through Gmail.', receipt=receipt)

    @staticmethod
    def _transition(chats, cid, message_id, old, new, content, **fields):
        message = chats.transition_action(cid, message_id, old, new, content, **fields)
        print('[HUSH ACTION] status', {'status': new}, flush=True)
        return message or chats.action_message(cid, message_id)
