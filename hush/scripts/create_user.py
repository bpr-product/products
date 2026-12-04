"""Provision a HUSH account; explicitly adopt pre-account projects for the first account."""
import argparse
import getpass
import re
from backend.source.dal.db_session import make_engine
from backend.source.dal.repositories.account_repository import AccountRepository
from backend.source.service.accounts.security import password_hash


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('email')
    p.add_argument('--claim-legacy',action='store_true',help='Assign existing unowned projects to the first account; never automatic.')
    args=p.parse_args()
    email=args.email.strip().lower()
    if len(email)>254 or not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+',email):
        p.error('Provide a valid email address.')
    password=getpass.getpass('Choose password (at least 12 characters): ')
    if not 12<=len(password)<=128 or password!=getpass.getpass('Confirm password: '):
        p.error('Passwords must match and be 12 to 128 characters.')
    engine=make_engine()
    try:
        AccountRepository(engine).create(email,password_hash(password),args.claim_legacy)
    except ValueError as exc:
        print(str(exc))
        return 1
    except Exception as exc:
        print('Could not provision account:',type(exc).__name__,'(check migration, duplicate email or legacy ownership).')
        return 1
    finally:
        engine.dispose()
    print('Account created. Sign in from HUSH.')
    return 0


if __name__=='__main__':
    raise SystemExit(main())
