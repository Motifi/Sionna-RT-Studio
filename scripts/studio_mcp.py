"""Run the offline SionnaRTStudio tools, using the project's existing Python environment."""
import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import sys

ENTRY = Path(__file__).resolve()
sys.path.insert(0, str(ENTRY.parents[1]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, help="Dedicated absolute directory. Required except for --schema.")
    how = parser.add_mutually_exclusive_group()
    how.add_argument("--schema", action="store_true", help="Print discovery schemas and exit.")
    how.add_argument("--inspect-workspace", action="store_true",
                     help="Print the actual host root, receipt counts and unpublished names. No recovery or writes.")
    how.add_argument("--client-config", action="store_true", help="Print mcpServers JSON and exit. Does not install it.")
    options = parser.parse_args()
    if options.schema:
        from backend.studio_agent.catalog import list_tools
        from backend.studio_agent.contract import API_VERSION
        print(json.dumps({"apiVersion": API_VERSION, "tools": list_tools()}, ensure_ascii=False, indent=2))
        return 0
    if not options.workspace or not options.workspace.is_absolute() or ".." in options.workspace.parts:
        parser.error("Supply --workspace /absolute/new/directory without '..'")
    if options.inspect_workspace or options.client_config:
        from backend.archive_fs import Directory, agent_root
        try:
            options.workspace = agent_root(options.workspace)
            Directory.open(options.workspace).check()
        except FileNotFoundError:
            if options.inspect_workspace:
                parser.error("Workspace does not exist. Nothing was created.")
        except (ValueError, OSError):
            parser.error("Use an unambiguous physical root. Only stock macOS /tmp and /var aliases are accepted.")
    if options.inspect_workspace:
        from backend.studio_agent.contract import AgentError
        from backend.studio_agent.workspace import inspect_workspace
        try:
            snapshot = inspect_workspace(options.workspace)
        except (AgentError, OSError, ValueError):
            parser.error("Cannot verify this workspace. Preserve it for local inspection.")
        print(json.dumps(snapshot, ensure_ascii=True, indent=2))
        return 0 if snapshot["metadata"] == "readable" else 1
    if options.client_config:
        command = {"type": "stdio", "command": os.path.abspath(sys.executable),
                   "args": ["-I", "-B", "-u", str(ENTRY), "--workspace", str(options.workspace)]}
        print(json.dumps({"mcpServers": {"studio": command}}, ensure_ascii=False, indent=2))
        return 0

    # Reserve a private copy of the protocol pipe before loading the solver.
    # Redirect fd 1 too: C/C++ startup output cannot share a JSON-RPC stream.
    # A buffered stream flushes again on close after EPIPE. Catch only pipe
    # failures here. Studio.__exit__ must still drain and persist the queue.
    with ExitStack() as stack:
        wire = os.fdopen(os.dup(sys.stdout.fileno()), "wb")
        os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
        from backend.studio_agent.mcp import serve
        studio = None

        def call(name, arguments):
            # Client discovery probes must neither create nor lock a project directory.
            nonlocal studio
            if studio is None:
                from backend.studio_agent.service import Studio
                studio = stack.enter_context(Studio(options.workspace))
            return studio.call(name, arguments)

        try:
            with wire:
                serve(call, sys.stdin.buffer, wire)
        except (BrokenPipeError, KeyboardInterrupt):
            return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
