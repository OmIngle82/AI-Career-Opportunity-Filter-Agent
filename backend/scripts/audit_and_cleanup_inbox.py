"""
One-time safe audit & cleanup script for broken-URL, wrong-domain, stale,
duplicate-exam, and duplicate-job opportunities in Inbox.

Defaults to --dry-run (read-only). Pass --apply to archive flagged items
(status = 'DISMISSED') and repair truncated https:// prefixes.
"""

import argparse
import os
import sys
import urllib.parse
import psycopg2
from dotenv import load_dotenv

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from services import sanitize_and_validate_apply_url, canonical_exam_family

load_dotenv(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env"))


def _get_conn():
    raw = os.getenv("DATABASE_URL")
    u = urllib.parse.urlparse(raw)
    q = urllib.parse.parse_qs(u.query)
    q.pop("pgbouncer", None)
    dsn = urllib.parse.urlunparse(u._replace(query=urllib.parse.urlencode(q, doseq=True)))
    return psycopg2.connect(dsn)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true", help="Actually apply cleanup updates to Supabase")
    args = parser.parse_args()

    conn = _get_conn()
    conn.autocommit = False
    cur = conn.cursor()

    cur.execute(
        """
        SELECT id, user_id, title, company, category, match_score, apply_url, created_at
        FROM public.opportunities
        WHERE status = 'INBOX'
        ORDER BY match_score DESC, created_at DESC
        """
    )
    rows = cur.fetchall()

    to_archive = []
    to_repair_url = []
    seen_exam_families = set()
    seen_title_company = set()

    for oid, uid, title, company, cat, score, apply_url, created_at in rows:
        t = (title or "").strip()
        c = (company or "").strip()
        low_t = t.lower()
        clean_url = sanitize_and_validate_apply_url(apply_url, category=cat)

        if not clean_url:
            to_archive.append((oid, f"invalid/blocked URL: {apply_url!r}", t, c, score))
            continue

        # Repair truncated prefix (e.g. ttps:// -> https://)
        if apply_url and clean_url != apply_url.strip():
            to_repair_url.append((oid, apply_url, clean_url, t))

        # Stale exam years
        if cat == "Exam" and ("2024" in low_t or "2023" in low_t):
            to_archive.append((oid, "stale exam year", t, c, score))
            continue

        # Duplicate exam families (keep highest-scored valid official one)
        if cat == "Exam":
            fam = canonical_exam_family(t)
            if fam:
                key = (uid, fam)
                if key in seen_exam_families:
                    to_archive.append((oid, f"duplicate exam family ({fam})", t, c, score))
                    continue
                seen_exam_families.add(key)

        # Exact (title, company) duplicates in Inbox
        tc_key = (uid, low_t, c.lower())
        if tc_key in seen_title_company:
            to_archive.append((oid, "duplicate (title, company)", t, c, score))
            continue
        seen_title_company.add(tc_key)

    print(f"Scanned {len(rows)} INBOX rows.")
    print(f"Would ARCHIVE (status='DISMISSED'): {len(to_archive)}")
    for item in to_archive:
        print(f"  - [{item[4]}] {item[2]} @ {item[3]} -> {item[1]}")

    print(f"Would REPAIR apply_url: {len(to_repair_url)}")
    for oid, old, new, t in to_repair_url[:15]:
        print(f"  - {t}: {old!r} -> {new!r}")

    if args.apply:
        for oid, *_ in to_archive:
            cur.execute("UPDATE public.opportunities SET status = 'DISMISSED' WHERE id = %s", (oid,))
        for oid, _old, new, _t in to_repair_url:
            cur.execute("UPDATE public.opportunities SET apply_url = %s WHERE id = %s", (new, oid))
        conn.commit()
        print("APPLIED cleanup successfully.")
    else:
        conn.rollback()
        print("DRY-RUN complete. No changes were written. Re-run with --apply to execute.")

    conn.close()


if __name__ == "__main__":
    main()
