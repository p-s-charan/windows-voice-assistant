r"""Quick check that every email account in .env works: run  .venv\Scripts\python check_email.py
Read-only: it only counts messages and shows the newest subject; nothing is changed or marked read."""
import mail_tools

if not mail_tools.ACCOUNTS:
    raise SystemExit("No email accounts set up. Fill in EMAIL_1_ADDRESS and EMAIL_1_APP_PASSWORD in .env.")

for acct in mail_tools.ACCOUNTS:
    print(f"\n{acct.name} ({acct.address})")
    if acct.is_gmail and not (len(acct.password) == 16 and acct.password.isalpha()):
        print(f"  This isn't an app password: Google app passwords are exactly 16 letters, but this one is "
              f"{len(acct.password)} characters{'' if acct.password.isalpha() else ' and has non-letters'}.\n"
              "  It looks like the normal account password, which Gmail refuses here. Create an app password at\n"
              "  https://myaccount.google.com/apppasswords (signed in to this account) and paste it into .env.")
        continue
    try:
        conn = mail_tools._connect(acct)
        try:
            unread = mail_tools._search(conn, acct, "unread", 0, "")
            important = mail_tools._search(conn, acct, "important_unread", 3, "")
            newest = mail_tools._search(conn, acct, "all", 0, "")[-1:]
            print(f"  OK - unread: {len(unread)}   important + unread (last 3 days): {len(important)}")
            if newest:
                msg, _ = mail_tools._fetch(conn, acct, newest[0], full=False)
                print("  Newest email:", mail_tools._decode(msg["Subject"]))
        finally:
            conn.logout()
    except RuntimeError as e:
        print(" ", e)
    except OSError as e:
        print(f"  Couldn't reach {acct.imap_host}. Check your internet connection. ({e})")
