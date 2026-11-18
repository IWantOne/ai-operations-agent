import argparse
import asyncio
import json
import hashlib
from pathlib import Path

from .application import Application
from .connectors.connections import Connections
from .database import Store
from .resources import directory
from .settings.platform import ROOT, database_target, read_settings
from .settings.service_lock import database_lock
from .tools.effiseller import build_client


async def serve(args, app_factory):
    from .api import start_panel
    store = Store(args.db)
    stores = {str(args.store_id): args.store_name} if args.store_id else {}
    connections = Connections(store, stores, args.connection_file)
    app = app_factory(store, connections)
    try:
        await connections.refresh()
    except Exception as exc:
        connections.load_stores()
        print(f"店铺列表刷新失败，使用上次同步结果：{exc}", flush=True)
    try:
        directory.refresh_amazon_stores(store, build_client(app))
    except Exception as exc:
        print(f"亚马逊店铺目录刷新失败，使用上次结果：{exc}", flush=True)
    app.recover()
    shutdown = asyncio.Event()
    panel = start_panel(app, args.port, shutdown_event=shutdown, connections=connections)
    print(f"Agent Platform: http://127.0.0.1:{args.port}", flush=True)
    try:
        while not shutdown.is_set():
            await app.tick()
            await asyncio.sleep(0.1)
    finally:
        try:
            await app.drain()
        finally:
            await asyncio.to_thread(panel.shutdown)
            await asyncio.to_thread(panel.server_close)
            store.close()


def main(argv=None, *, app_factory=Application):
    config = read_settings()
    service = config["service"]
    parser = argparse.ArgumentParser(description="Agent platform backend")
    commands = parser.add_subparsers(dest="command", required=True)
    web = commands.add_parser("serve", help="Start the local API and Vue workbench")
    web.add_argument("--db", help="SQLite file or PostgreSQL connection URL")
    web.add_argument("--port", type=int, default=service["port"])
    web.add_argument("--store-id", help="Authorized Ziniao store ID; supply together with --store-name")
    web.add_argument("--store-name", help="Exact Ziniao store name; supply together with --store-id")
    web.add_argument("--state-dir", default=str(ROOT / service["state_dir"]))
    inspect = commands.add_parser("inspect", help="Read database queue/window/pull counts")
    inspect.add_argument("--db")
    args = parser.parse_args(argv)
    if args.command == "serve":
        if args.store_id is None and args.store_name is None:
            stores = config.get("ziniao", {})
            args.store_id = stores.get("store_id")
            args.store_name = stores.get("store_name")
        if (args.store_id is None) != (args.store_name is None):
            parser.error("--store-id 与 --store-name 必须同时提供")
        if args.store_id is not None and (not str(args.store_id).isdigit() or not str(args.store_name).strip()):
            parser.error("店铺 ID 必须是数字，店铺名称不能为空")
    if not args.db:
        args.db = database_target(config["database"])
    if args.command == "serve":
        try:
            identity = args.db if args.db.startswith(("postgres://", "postgresql://")) else str(Path(args.db).resolve())
            key = hashlib.sha256(identity.encode()).hexdigest()[:20]
            args.connection_file = Path(args.state_dir) / (key + ".connection")
            with database_lock(args.db):
                asyncio.run(serve(args, app_factory))
        except KeyboardInterrupt:
            pass
    else:
        with Store(args.db) as store:
            print(json.dumps({table: store.all(f"SELECT * FROM {table} ORDER BY id") for table in
                              ("detail_task", "detail_run", "resource_info", "resource_lease", "pull_run")},
                             ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
