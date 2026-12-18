"""Run with python -m scripts.wallet_sandbox. No network, existing database or store credentials."""

import os
import secrets
import subprocess
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import jwt
import psycopg
from cryptography.fernet import Fernet
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core.config import get_settings
from app.routers.revenuecat import router
from app.services import plantao_purchases

SITE = Path(__file__).resolve().parents[2] / "flueai"
PAIRS = {"APP_STORE": "ios-test", "PLAY_STORE": "android-test"}


@contextmanager
def local_database():
    if not __debug__:
        raise RuntimeError("Assertions must be enabled")
    with tempfile.TemporaryDirectory(prefix="flua-wallet-", dir="/tmp") as folder:
        data = Path(folder) / "db"
        env = {"PATH": os.environ["PATH"], "LC_ALL": "C", "PGHOST": folder,
               "PGPORT": "5432", "PGUSER": "postgres", "PGDATABASE": "postgres"}

        def run(*cmd):
            subprocess.run(cmd, check=True, env=env, cwd=SITE, stdout=subprocess.DEVNULL)

        def sql(*args):
            run("psql", "-X", "-q", "-v", "ON_ERROR_STOP=1", *args)

        run("initdb", "-D", data, "-U", "postgres", "--encoding=UTF8", "--auth-local=trust", "--auth-host=reject")
        run("pg_ctl", "-D", data, "-l", Path(folder) / "postgres.log", "-o", f"-k {folder} -c listen_addresses=''",
            "-w", "start")
        try:
            sql("-f", "supabase/tests/fixtures/plantao_wallet.sql")
            sql("-c", """ALTER TABLE public.voice_session_metrics ADD COLUMN language text;
                CREATE OR REPLACE FUNCTION public.update_updated_at_column() RETURNS trigger
                LANGUAGE plpgsql AS $$ BEGIN NEW.updated_at := now(); RETURN NEW; END $$;""")
            sql("-f", "supabase/migrations/20261211_plantao_sessions.sql")
            for name in ("20261218000100_plantao_wallet", "20261218000200_plantao_wallet_commerce",
                         "20261218000300_plantao_calls", "20261218000400_plantao_target_language"):
                sql("-f", f"supabase/migrations/{name}.sql")
            for case in ("wallet", "wallet_commerce", "calls", "topups", "target_language"):
                sql("-f", f"supabase/tests/plantao_{case}.test.sql")
                print("OK SQL", case)
            with psycopg.connect(host=folder, user="postgres", dbname="postgres", port=5432) as conn:
                assert Path(conn.execute("SHOW data_directory").fetchone()[0]).samefile(data)
                assert conn.execute("SHOW listen_addresses").fetchone()[0] == ""
                yield conn
        finally:
            run("pg_ctl", "-D", data, "-m", "fast", "-w", "stop")


def exercise(client, conn, cfg, store, minutes):
    owner = str(uuid4())
    email = owner + "@example.test"
    conn.execute("INSERT INTO auth.users(id,email) VALUES (%s,%s)", (owner, email))
    conn.execute("INSERT INTO public.profiles(id) VALUES (%s)", (owner,))
    token = jwt.encode({"sub": owner, "email": email, "aud": "authenticated", "exp": int(time.time()) + 300},
                       cfg.supabase_jwt_secret, algorithm="HS256")
    event = {"store": store, "app_id": PAIRS[store], "app_user_id": owner, "product_id": f"flueai_plantao_{minutes}",
             "transaction_id": str(uuid4()), "environment": "SANDBOX", "type": "NON_RENEWING_PURCHASE",
             "event_timestamp_ms": int(time.time() * 1000)}

    def send(expected, status=200, **changes):
        event["event_timestamp_ms"] += 1
        response = client.post("/api/revenuecat/webhook", json={"event": dict(event, id=str(uuid4()), **changes)},
                               headers={"Authorization": cfg.revenuecat_webhook_auth})
        assert response.status_code == status, response.status_code
        response = client.get("/api/revenuecat/wallet", headers={"Authorization": f"Bearer {token}"})
        assert response.status_code == 200, response.status_code
        balance = response.json()
        assert balance["paidSeconds"] == expected and balance["freeSeconds"] == 300
        assert sorted(p["seconds"] for p in balance["products"]) == [1200, 3600]

    seconds = minutes * 60
    send(0, environment="PRODUCTION")
    send(0, 503, app_id=next(app for key, app in PAIRS.items() if key != store))
    send(seconds)
    send(seconds)
    # Simulate previous usage here. The SQL tests above exercise the actual session clock.
    conn.execute("UPDATE public.plantao_wallet_lots SET used_seconds=43 WHERE user_id=%s AND kind='paid'", (owner,))
    send(seconds - 43)
    send(0, type="CANCELLATION")
    send(0)
    restored = seconds - 43 if store == "APP_STORE" else 0
    send(restored, type="REFUND_REVERSED")
    send(restored + seconds, transaction_id=str(uuid4()))
    print(f"OK {store} {minutes} min: environment, pairing, duplicate, usage, refund, reversal, repurchase")


@contextmanager
def sandbox():
    with local_database() as conn:
        async def rpc(name, values):
            queries = {
                "plantao_receipt_event": "SELECT public.plantao_receipt_event(%(p_user_id)s,%(p_store)s,"
                "%(p_transaction_hash)s,%(p_product_id)s,%(p_type)s,%(p_event_ms)s)",
                "plantao_wallet_balance": "SELECT public.plantao_wallet_balance(%(p_user_id)s,%(p_identity)s,"
                "%(p_email)s,%(p_launch_at)s)",
            }
            conn.execute("SET LOCAL ROLE service_role")
            result = conn.execute(queries[name], values).fetchone()[0]
            conn.execute("RESET ROLE")
            return result

        async def receipts(table, filters, **_):
            assert table == "plantao_receipts" and filters["refunded"] == "false"
            row = conn.execute("SELECT id,product_id FROM public.plantao_receipts WHERE user_id=%s "
                               "AND NOT refunded AND applied_at IS NOT NULL ORDER BY applied_at DESC,id DESC LIMIT 1",
                               (filters["user_id"],)).fetchone()
            return [{"id": str(row[0]), "product_id": row[1]}] if row else []

        cfg = get_settings()
        with patch.multiple(cfg, app_env="staging", plantao_wallet_enabled=True, plantao_packs_enabled=True,
                            plantao_wallet_launch_at="2020-01-01T00:00:00Z", plantao_packs_120_enabled=False,
                            plantao_media_key=Fernet.generate_key().decode(), perk_identity_secret=secrets.token_hex(32),
                            supabase_url="", supabase_service_key="", supabase_jwt_secret=secrets.token_hex(32),
                            revenuecat_webhook_auth=secrets.token_hex(32), plantao_packs_environment="SANDBOX",
                            plantao_packs_app_ids="APP_STORE:ios-test,PLAY_STORE:android-test"), \
                patch.multiple(plantao_purchases.db, rpc=rpc, select_many=receipts):
            yield conn, cfg


def main():
    app = FastAPI()
    app.include_router(router)
    with sandbox() as (conn, cfg), TestClient(app) as client:
        assert client.get("/api/revenuecat/wallet").status_code == 401
        for store in PAIRS:
            for minutes in (20, 60):
                exercise(client, conn, cfg, store, minutes)


if __name__ == "__main__":
    main()
