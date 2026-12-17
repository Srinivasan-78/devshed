#!/usr/bin/env python3
"""Appends a deployment/rollback event to a JSON log the dashboard reads."""
import argparse
import contextlib
import json
import os
import shutil
import sys
import tempfile
import time

try:
    import fcntl
except ImportError:  # Windows does not provide fcntl
    fcntl = None

try:
    import msvcrt
except ImportError:
    msvcrt = None


@contextlib.contextmanager
def _exclusive_lock(lock_path: str):
    """Acquire an exclusive advisory lock on POSIX (fcntl) or Windows (msvcrt)."""
    if fcntl is not None:
        with open(lock_path, "a+", encoding="utf-8") as lock_file:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
        return

    if msvcrt is not None:
        with open(lock_path, "a+", encoding="utf-8") as lock_file:
            lock_file.seek(0)
            while True:
                try:
                    msvcrt.locking(lock_file.fileno(), msvcrt.LK_LOCK, 1)
                    break
                except OSError:
                    time.sleep(0.05)
            try:
                yield
            finally:
                lock_file.seek(0)
                with contextlib.suppress(OSError):
                    msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)
        return

    yield


def append_event(log_path: str, status: str, version: str, reason: str | None = None) -> None:
    """Safely append an event to a JSON array log file."""
    abs_log_path = os.path.abspath(log_path)
    log_dir = os.path.dirname(abs_log_path)
    os.makedirs(log_dir, exist_ok=True)
    lock_path = abs_log_path + ".lock"

    with _exclusive_lock(lock_path):
        events = []
        if os.path.exists(abs_log_path):
            with open(abs_log_path, encoding="utf-8") as f:
                try:
                    events = json.load(f)
                except json.JSONDecodeError as exc:
                    backup_path = f"{abs_log_path}.corrupt.{int(time.time())}"
                    shutil.copy2(abs_log_path, backup_path)
                    raise ValueError(
                        f"Corrupt JSON in {abs_log_path} (backed up to {backup_path}): {exc}"
                    ) from exc
            if not isinstance(events, list):
                backup_path = f"{abs_log_path}.corrupt.{int(time.time())}"
                shutil.copy2(abs_log_path, backup_path)
                raise ValueError(
                    f"Expected JSON array in {abs_log_path}, got {type(events).__name__} "
                    f"(backed up to {backup_path})"
                )

        events.append(
            {
                "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "version": version,
                "status": status,
                "reason": reason,
            }
        )

        # Write via a unique temp file + rename so an interrupted run cannot leave
        # the log truncated or half-written for the dashboard to read.
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=log_dir,
            prefix=".deployments.",
            suffix=".tmp",
            delete=False,
        ) as f:
            tmp_path = f.name
            json.dump(events, f, indent=2)
            f.write("\n")

        try:
            os.replace(tmp_path, abs_log_path)
        except Exception:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)
            raise


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--status", required=True, choices=["success", "rollback", "failed"])
    parser.add_argument("--version", required=True)
    parser.add_argument("--log-path", required=True)
    parser.add_argument("--reason", default=None)
    args = parser.parse_args()

    try:
        append_event(args.log_path, args.status, args.version, args.reason)
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
