"""Create the first administrator from the command line.

On an online server this closes the "first visitor creates the admin" window:
run it before the site is reachable. It does nothing once an admin exists.
"""
import getpass
import sys

from accounts import AccountError, accounts


def main():
    if not accounts.status()['setup_required']:
        print('An administrator already exists. Sign in on the website to manage accounts.')
        return 0
    schools = accounts.schools()
    print('Create the first administrator account.')
    for school in schools:
        print(f"  {school['id']}: {school['name']}")
    username = input('Admin username: ').strip()
    while True:
        try:
            school_id = int(input('School number from the list above: ').strip())
        except ValueError:
            continue
        if any(school['id'] == school_id for school in schools):
            break
    while True:
        password = getpass.getpass('Password (10 to 128 characters): ')
        if password != getpass.getpass('Repeat the password: '):
            print('The passwords are different. Try again.')
            continue
        try:
            accounts.create({'username': username, 'school_id': school_id, 'password': password},
                            bootstrap=True)
        except AccountError as exc:
            print(exc)
            if 'password' in str(exc).lower():
                continue
            return 1
        break
    print(f'Administrator "{username}" created. Sign in on the website with this account.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
