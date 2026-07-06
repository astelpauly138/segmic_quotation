"""Launcher for the Segmic Quotation Generator.

Pick a backend:
    python run.py --hostinger    # IMAP/SMTP  → ai-estimation@segmic.com
    python run.py --personal     # MS Graph   → a.pauly@analytica-data.com

Other options:
    --port 8000
    --host 127.0.0.1
    --reload            (dev auto-reload)
"""
import argparse
import os
import sys


def main():
    ap = argparse.ArgumentParser(description="Run the Segmic Quotation Generator.")
    grp = ap.add_mutually_exclusive_group()
    grp.add_argument("--hostinger", action="store_true",
                     help="Use Hostinger IMAP/SMTP (ai-estimation@segmic.com)")
    grp.add_argument("--personal", action="store_true",
                     help="Use Microsoft Graph (a.pauly@analytica-data.com)")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--reload", action="store_true")
    args = ap.parse_args()

    if args.personal:
        os.environ["EMAIL_BACKEND"] = "graph"
    else:
        # default (--hostinger or nothing)
        os.environ["EMAIL_BACKEND"] = "hostinger"

    backend = os.environ["EMAIL_BACKEND"]
    print(f"Starting with EMAIL_BACKEND={backend}", flush=True)

    import uvicorn
    uvicorn.run(
        "app.main:app",
        host=args.host,
        port=args.port,
        reload=args.reload,
    )


if __name__ == "__main__":
    main()
