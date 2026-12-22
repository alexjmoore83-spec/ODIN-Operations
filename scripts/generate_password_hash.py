#!/usr/bin/env python3
"""
Secure Password Hash Generator.
Generates cryptographically secure password hashes using scrypt for local deployment configuration.
Never prints or stores passwords in plaintext.
"""

import argparse
import getpass
import sys
from pathlib import Path

# Add project root to sys.path
BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from app.auth.password import hash_password, verify_password


def main():
    parser = argparse.ArgumentParser(
        description="Generate a secure password hash for ODIN Operations accounts."
    )
    parser.add_argument(
        "--password",
        "-p",
        help="Password to hash (Warning: passing on CLI may save to shell history). If omitted, prompts securely.",
        default=None,
    )
    parser.add_argument(
        "--algorithm",
        "-a",
        choices=["scrypt", "pbkdf2"],
        default="scrypt",
        help="Hashing algorithm (default: scrypt).",
    )
    args = parser.parse_args()

    if args.password:
        pwd = args.password
    else:
        pwd = getpass.getpass("Enter password to hash: ")
        confirm = getpass.getpass("Confirm password: ")
        if pwd != confirm:
            print("Error: Passwords do not match.", file=sys.stderr)
            sys.exit(1)

    if len(pwd) < 8:
        print("Warning: Password is shorter than 8 characters. Minimum 8 characters recommended.", file=sys.stderr)

    hashed = hash_password(pwd, algorithm=args.algorithm)
    assert verify_password(pwd, hashed), "Self-verification check failed."

    print("\nGenerated Secure Password Hash:")
    print(hashed)
    print("\nCopy this value to your .env file, for example:")
    print("AUTH_ADMIN_PASSWORD_HASH=" + hashed)
    print("or")
    print("AUTH_ANALYST1_PASSWORD_HASH=" + hashed)


if __name__ == "__main__":
    main()
