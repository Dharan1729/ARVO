"""Run one SQL statement on the isolated llw_e2e DB; print rows tab-separated (psql -At style). Never targets `llw`."""
import sys, psycopg
with psycopg.connect("postgresql://llw:llw_dev_pw@localhost:5433/llw_e2e", connect_timeout=10, autocommit=True) as c:
    c.execute("SET statement_timeout = '30s'")
    cur = c.execute(sys.argv[1])
    if cur.description:
        for r in cur.fetchall():
            print("\t".join("" if v is None else str(v) for v in r))
