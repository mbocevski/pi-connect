"""`pi-connect`: the person's commands, over the daemon's admin socket."""

from __future__ import annotations

import argparse
import io
import json
import socket
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from .paths import runtime_dir


class CliError(Exception):
    pass


class Admin:
    """One request to the admin socket, and its answers."""

    #: The runtime directory; the --runtime-dir option sets it.
    directory: Path | None = None

    def __init__(self, request: dict[str, Any]) -> None:
        path = (Admin.directory or runtime_dir()) / "admin.sock"
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            self.sock.connect(str(path))
        except (FileNotFoundError, ConnectionRefusedError):
            raise CliError(
                "pi-connectd isn't running on this machine. Start it with: systemctl --user "
                "start pi-connect (or run pi-connectd)"
            ) from None
        self.file = self.sock.makefile("rw", encoding="utf-8", newline="\n")
        self.write(request)

    def write(self, msg: dict[str, Any]) -> None:
        self.file.write(json.dumps(msg) + "\n")
        self.file.flush()

    def lines(self) -> Iterator[dict[str, Any]]:
        for line in self.file:
            yield json.loads(line)

    def close(self) -> None:
        self.file.close()
        self.sock.close()


def call(request: dict[str, Any]) -> dict[str, Any]:
    admin = Admin(request)
    try:
        for msg in admin.lines():
            if msg.get("ok") is False:
                fix = f"\n{msg['fix']}" if msg.get("fix") else ""
                raise CliError(f"{msg.get('error')}{fix}")
            return msg
        raise CliError("pi-connectd closed the connection")
    finally:
        admin.close()


def cmd_status(_args: argparse.Namespace) -> None:
    s = call({"op": "status"})
    role = "device" if s["device"] else "host"
    print(f"{s['machine']} ({role})")
    if not s["relay"]:
        print("not connected: run /connect in Pi, or pi-connect setup --relay <url>")
        return
    link = "connected" if s.get("connected") else "offline"
    print(f"relay   {s['relay']} ({link})")
    print(f"fleet   {', '.join(s.get('members') or []) or 'not paired yet'}")
    if s.get("pair_again"):
        print("pi-connect was upgraded and can't use its old pairing: run pi-connect pair")
    print(f"here    {s['sessions']} Pi session(s)")


def cmd_setup(args: argparse.Namespace) -> None:
    request: dict[str, Any] = {"op": "setup"}
    if args.relay:
        request["relay"] = args.relay
    if args.name:
        request["name"] = args.name
    if args.device is not None:
        request["device"] = args.device
    s = call(request)
    print(f"{s['machine']} is set up as a {'device' if s['device'] else 'host'}.")


def cmd_pair(args: argparse.Namespace) -> None:
    request: dict[str, Any] = {"op": "pair"}
    if args.link:
        request["link"] = args.link
    admin = Admin(request)
    try:
        for msg in admin.lines():
            if msg.get("ok") is False:
                raise CliError(f"{msg.get('error')}\n{msg.get('fix', '')}".strip())
            step = msg.get("step")
            if step == "link":
                print("On the other machine, run:\n")
                print(f"  pi-connect pair {msg['url']}\n")
                print("Waiting for it (10 minutes)...")
            elif step == "waiting":
                print("Joining...")
            elif step == "joined":
                print(f"{msg['peer']} is here. Checking the code...")
            elif step == "code":
                me, peer = msg["names"]
                print(f"\n  {msg['emoji']}\n  {msg['words']}\n  {me} · {peer}\n")
                print(f"{peer} shows the same, with the names the other way round?")
                answer = input("Same on both screens? [y/n] ").strip().lower()
                admin.write({"answer": answer in ("y", "yes")})
            elif step == "confirmed":
                print("Waiting for the other side...")
            elif step == "done":
                print(f"Paired with {msg['peer']}.")
                return
            elif step == "failed":
                raise CliError(f"Pairing failed: {msg['error']}\n{msg.get('fix', '')}".strip())
        raise CliError("pi-connectd closed the connection")
    finally:
        admin.close()


def cmd_sessions(_args: argparse.Namespace) -> None:
    s = call({"op": "sessions"})
    rows = [("here", x) for x in s["local"]] + [(x["machine"], x) for x in s["remote"]]
    if not rows:
        print("No sessions.")
        return
    for machine, x in rows:
        state = "offline" if x.get("online") is False else x["state"]
        print(f"{machine:<12} {state:<8} {x['name']:<24} {x['session']}")


def cmd_prompt(args: argparse.Namespace) -> None:
    s = call({"op": "sessions"})
    matches = [
        x
        for x in s["remote"]
        if x["machine"] == args.machine and args.session in (x["name"], x["session"])
    ]
    if len(matches) != 1:
        raise CliError(f"no one session named {args.session!r} on {args.machine}")
    target = matches[0]
    msg = {"t": "prompt", "session": target["session"], "text": args.text}
    call({"op": "send", "group": target["group"], "msg": msg})
    print(f"Sent to {args.machine}/{target['name']}.")


def cmd_remove(args: argparse.Namespace) -> None:
    request: dict[str, Any] = {"op": "remove", "name": args.machine}
    if args.move:
        request["move"] = True
    r = call(request)
    if r.get("moved"):
        print(
            f"Moving your fleet to new groups without {r['removed']}. Each machine follows "
            "as it comes online; its sessions show again once it has."
        )
    else:
        print(f"Removed {r['removed']} from your fleet.")


def cmd_leave(_args: argparse.Namespace) -> None:
    call({"op": "leave"})
    print("This machine left its fleet. Pair it again with pi-connect pair.")


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="pi-connect", description="Your Pi sessions, everywhere.")
    p.add_argument("--runtime-dir", type=Path, help=argparse.SUPPRESS)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status", help="this machine and its fleet").set_defaults(func=cmd_status)
    setup = sub.add_parser("setup", help="connect this machine to a relay")
    setup.add_argument(
        "--relay",
        help="the relay's wss:// URL (needed for a new machine; the same on every machine)",
    )
    setup.add_argument("--name", help="this machine's name (default: the host name)")
    role = setup.add_mutually_exclusive_group()
    role.add_argument("--device", dest="device", action="store_true", default=None)
    role.add_argument("--host", dest="device", action="store_false")
    setup.set_defaults(func=cmd_setup)
    pair = sub.add_parser("pair", help="pair with another machine (show a link, or use one)")
    pair.add_argument("link", nargs="?", help="the link the other machine shows")
    pair.set_defaults(func=cmd_pair)
    sub.add_parser("sessions", help="every session you can reach").set_defaults(func=cmd_sessions)
    prompt = sub.add_parser("prompt", help="send a prompt to a session on another machine")
    prompt.add_argument("machine")
    prompt.add_argument("session", help="the session's name or id")
    prompt.add_argument("text")
    prompt.set_defaults(func=cmd_prompt)
    remove = sub.add_parser("remove", help="take a machine out of your fleet (from a device)")
    remove.add_argument("machine")
    remove.add_argument(
        "--move",
        action="store_true",
        help="for a machine that owns the fleet's groups (a lost device): move everyone else "
        "to new groups without it",
    )
    remove.set_defaults(func=cmd_remove)
    sub.add_parser("leave", help="take this machine out of its fleet").set_defaults(func=cmd_leave)
    return p


def main(argv: list[str] | None = None) -> None:
    # Line by line even into a pipe: a pairing's link must show while it waits.
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(line_buffering=True)
    args = parser().parse_args(argv)
    Admin.directory = args.runtime_dir
    try:
        args.func(args)
    except CliError as e:
        print(e, file=sys.stderr)
        raise SystemExit(1) from None
    except KeyboardInterrupt:
        raise SystemExit(130) from None
