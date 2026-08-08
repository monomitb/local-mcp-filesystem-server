#!/usr/bin/env python3
"""Minimal MCP server (stdio, JSON-RPC 2.0) exposing read-only filesystem
browsing tools, sandboxed to the user's home directory. Pure stdlib, no
third-party MCP SDK required."""

import json
import os
import sys
import fnmatch

ROOT = os.path.realpath(os.path.expanduser("~"))
MAX_READ_BYTES = 200_000

TOOLS = [
    {
        "name": "list_directory",
        "description": "List files and subdirectories at a path under the user's home directory.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Absolute or ~-relative path. Defaults to home directory."},
            },
        },
    },
    {
        "name": "read_file",
        "description": "Read a UTF-8 text file's contents (truncated to 200KB).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Absolute or ~-relative path to the file."},
            },
            "required": ["path"],
        },
    },
    {
        "name": "get_file_info",
        "description": "Get metadata (size, type, modified time, permissions) for a file or directory.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Absolute or ~-relative path."},
            },
            "required": ["path"],
        },
    },
    {
        "name": "search_files",
        "description": "Recursively search for files under a path whose name matches a glob pattern (e.g. '*.py').",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Directory to search under. Defaults to home directory."},
                "pattern": {"type": "string", "description": "Glob pattern to match filenames against."},
                "max_results": {"type": "integer", "description": "Cap on number of matches. Default 200."},
            },
            "required": ["pattern"],
        },
    },
    {
        "name": "get_folder_size",
        "description": "Recursively calculate the total size of a directory. Optionally break down sizes by immediate child.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Directory to measure. Defaults to home directory."},
                "breakdown": {"type": "boolean", "description": "If true, also report the size of each immediate child entry. Default false."},
            },
        },
    },
]


def resolve(path):
    if not path:
        path = ROOT
    expanded = os.path.expanduser(path)
    full = expanded if os.path.isabs(expanded) else os.path.join(ROOT, expanded)
    real = os.path.realpath(full)
    if real != ROOT and not real.startswith(ROOT + os.sep):
        raise PermissionError(f"Access denied: '{path}' is outside the home directory sandbox")
    return real


def tool_list_directory(args):
    path = resolve(args.get("path", ""))
    if not os.path.isdir(path):
        raise NotADirectoryError(f"'{path}' is not a directory")
    entries = []
    for name in sorted(os.listdir(path)):
        full = os.path.join(path, name)
        kind = "dir" if os.path.isdir(full) else ("link" if os.path.islink(full) else "file")
        entries.append(f"{kind:4}  {name}")
    return "\n".join(entries) if entries else "(empty directory)"


def tool_read_file(args):
    path = resolve(args["path"])
    if not os.path.isfile(path):
        raise FileNotFoundError(f"'{path}' is not a file")
    with open(path, "rb") as f:
        data = f.read(MAX_READ_BYTES + 1)
    truncated = len(data) > MAX_READ_BYTES
    data = data[:MAX_READ_BYTES]
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return f"[binary file, {os.path.getsize(path)} bytes — not shown]"
    if truncated:
        text += f"\n\n[... truncated, file exceeds {MAX_READ_BYTES} bytes ...]"
    return text


def tool_get_file_info(args):
    path = resolve(args["path"])
    st = os.stat(path)
    import stat as statmod
    import datetime
    info = {
        "path": path,
        "type": "directory" if statmod.S_ISDIR(st.st_mode) else "file",
        "size_bytes": st.st_size,
        "modified": datetime.datetime.fromtimestamp(st.st_mtime).isoformat(),
        "permissions": oct(st.st_mode & 0o777),
    }
    return "\n".join(f"{k}: {v}" for k, v in info.items())


def tool_search_files(args):
    path = resolve(args.get("path", ""))
    pattern = args["pattern"]
    max_results = int(args.get("max_results", 200))
    matches = []
    for dirpath, dirnames, filenames in os.walk(path):
        for name in filenames:
            if fnmatch.fnmatch(name, pattern):
                matches.append(os.path.join(dirpath, name))
                if len(matches) >= max_results:
                    return "\n".join(matches) + f"\n\n[stopped at {max_results} results]"
    return "\n".join(matches) if matches else "(no matches)"


def human_size(num_bytes):
    size = float(num_bytes)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            return f"{size:.1f}{unit}" if unit != "B" else f"{int(size)}{unit}"
        size /= 1024


def dir_size(path):
    total = 0
    for dirpath, dirnames, filenames in os.walk(path, onerror=lambda e: None):
        for name in filenames:
            full = os.path.join(dirpath, name)
            if not os.path.islink(full):
                try:
                    total += os.path.getsize(full)
                except OSError:
                    pass
    return total


def tool_get_folder_size(args):
    path = resolve(args.get("path", ""))
    if not os.path.isdir(path):
        raise NotADirectoryError(f"'{path}' is not a directory")

    if not args.get("breakdown"):
        total = dir_size(path)
        return f"{path}: {human_size(total)} ({total} bytes)"

    rows = []
    grand_total = 0
    for name in sorted(os.listdir(path)):
        full = os.path.join(path, name)
        if os.path.islink(full):
            continue
        size = os.path.getsize(full) if os.path.isfile(full) else dir_size(full)
        grand_total += size
        rows.append((size, name))
    rows.sort(reverse=True)
    lines = [f"{human_size(size):>10}  {name}" for size, name in rows]
    lines.append(f"{human_size(grand_total):>10}  TOTAL ({path})")
    return "\n".join(lines)


HANDLERS = {
    "list_directory": tool_list_directory,
    "read_file": tool_read_file,
    "get_file_info": tool_get_file_info,
    "search_files": tool_search_files,
    "get_folder_size": tool_get_folder_size,
}


def send(msg):
    sys.stdout.write(json.dumps(msg) + "\n")
    sys.stdout.flush()


def handle(req):
    req_id = req.get("id")
    method = req.get("method")
    params = req.get("params", {}) or {}

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": "2024-11-05",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "local-filesystem", "version": "0.1.0"},
            },
        }

    if method == "notifications/initialized":
        return None

    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}}

    if method == "tools/call":
        name = params.get("name")
        args = params.get("arguments", {}) or {}
        handler = HANDLERS.get(name)
        if handler is None:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32601, "message": f"Unknown tool: {name}"},
            }
        try:
            text = handler(args)
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"content": [{"type": "text", "text": text}], "isError": False},
            }
        except Exception as e:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"content": [{"type": "text", "text": f"Error: {e}"}], "isError": True},
            }

    if req_id is not None:
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32601, "message": f"Unknown method: {method}"},
        }
    return None


def main():
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            continue
        resp = handle(req)
        if resp is not None:
            send(resp)


if __name__ == "__main__":
    main()
