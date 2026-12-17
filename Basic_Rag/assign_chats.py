"""Give chats that have no owner (created before sign-in existed) to a user account.

Run from the project root after the account exists in Supabase (Authentication -> Users):

    python -m Basic_Rag.assign_chats you@example.com
"""
import argparse
import sys
from uuid import UUID

import requests

from . import config, db, persistence


def find_user_id(email):
    """Look up a Supabase Auth user by email with the service key."""
    headers = {"apikey": config.SUPABASE_SERVICE_ROLE_KEY}
    if config.SUPABASE_SERVICE_ROLE_KEY.startswith("eyJ"):
        headers["Authorization"] = f"Bearer {config.SUPABASE_SERVICE_ROLE_KEY}"
    page = 1
    while True:
        response = requests.get(
            f"{config.SUPABASE_URL}/auth/v1/admin/users",
            headers=headers,
            params={"page": page, "per_page": 200},
            timeout=30,
        )
        response.raise_for_status()
        users = response.json().get("users", [])
        for user in users:
            if (user.get("email") or "").lower() == email.lower():
                return UUID(user["id"])
        if len(users) < 200:
            return None
        page += 1


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("email")
    args = parser.parse_args()
    if not (config.SUPABASE_URL and config.SUPABASE_SERVICE_ROLE_KEY and config.DATABASE_URL):
        sys.exit("Set DATABASE_URL, SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY first.")

    user_id = find_user_id(args.email)
    if user_id is None:
        sys.exit(f"No Supabase user with the email {args.email}. Create it under Authentication -> Users first.")
    count = persistence.assign_unowned(user_id)
    print(f"Assigned {count} chat(s) to {args.email}.")
    db.close()


if __name__ == "__main__":
    main()
