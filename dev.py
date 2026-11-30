"""Run both local services, and shut them down together with Ctrl+C."""
import argparse
from pathlib import Path
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parent


def backend_files():
    base = ROOT / "backend"
    files = [*base.glob("*.py"), base / "fixtures.json", base / ".env"]
    return {p: p.stat().st_mtime_ns for p in files if p.is_file()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=5173, help="frontend port")
    parser.add_argument("--backend-port", type=int, default=8765)
    parser.add_argument("--db", help="use a separate SQLite database for rehearsal")
    args = parser.parse_args()
    backend = [sys.executable, "-u", "-m", "backend.server", "--port", str(args.backend_port)]
    if args.db:
        backend.extend(["--db", args.db])
    frontend = [sys.executable, "-u", str(ROOT / "dev_frontend.py"),
                "--port", str(args.port), "--backend-port", str(args.backend_port)]
    processes = []
    try:
        for command in (backend, frontend):
            processes.append(subprocess.Popen(command, cwd=ROOT))
        previous = backend_files()
        while all(process.poll() is None for process in processes):
            time.sleep(0.6)
            snapshot = backend_files()
            if snapshot != previous:
                previous = snapshot
                print("检测到后端修改，正在重新载入…", flush=True)
                processes[0].terminate()
                processes[0].wait()
                processes[0] = subprocess.Popen(backend, cwd=ROOT)
        return 1
    except KeyboardInterrupt:
        return 0
    finally:
        for process in processes:
            if process.poll() is None:
                process.terminate()
        for process in processes:
            process.wait()


if __name__ == "__main__":
    raise SystemExit(main())
