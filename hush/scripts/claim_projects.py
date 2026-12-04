"""Operator-only: explicitly assign selected unowned legacy projects to a verified account."""
import argparse
from backend.source.dal.db_session import make_engine
from backend.source.dal.repositories.account_repository import AccountRepository
from backend.source.dal.repositories.project_repository import ID
from backend.source.service.accounts.lifecycle import email_address


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--list',action='store_true',help='List unowned project IDs and names; no changes.')
    parser.add_argument('--email');parser.add_argument('--project',action='append',default=[])
    parser.add_argument('--confirm',action='store_true',help='Explicitly approve the specified ownership changes.')
    args=parser.parse_args();engine=make_engine();repo=AccountRepository(engine)
    try:
        if args.list:
            for row in repo.db.execute('SELECT id,name FROM projects WHERE user_id IS NULL ORDER BY created_ts,id'):
                print(row['id'],row['name'])
            return 0
        if not args.email or not args.project or not args.confirm:parser.error('Specify --email, one or more --project IDs, and --confirm.')
        if any(not ID.fullmatch(pid) for pid in args.project):parser.error('Invalid project ID.')
        email=email_address(args.email);user=repo.by_email(email)
        if not user or not user['email_verified_at'] or user['disabled_at']:parser.error('A verified, active account is required.')
        uid=str(user['id'])
        with repo.lock(uid),repo.db:
            current=repo.user(uid)
            if not current or current['disabled_at'] or not current['email_verified_at'] or current['email']!=email:
                raise ValueError('Account changed; verify ownership again.')
            for pid in sorted(set(args.project)):
                row=repo.db.execute('SELECT id FROM projects WHERE id=? AND user_id IS NULL FOR UPDATE',(pid,)).fetchone()
                if not row:raise ValueError('A selected project is missing or already owned. No projects were transferred.')
                repo.db.execute('UPDATE projects SET user_id=CAST(? AS uuid) WHERE id=? AND user_id IS NULL',(uid,pid))
            repo.event(uid,'legacy_projects_assigned')
        print('Selected projects assigned. No project data was copied or deleted.')
        return 0
    except Exception as exc:
        print('Ownership change failed:',type(exc).__name__,'(check selected IDs, ownership and duplicate project names).')
        return 1
    finally:engine.dispose()


if __name__=='__main__':raise SystemExit(main())
