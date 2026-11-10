"""Read-only, model-free MCP for the pet's memory (separate from Astra's MCP)."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from r10.loop.memory import Memory
from r10.loop.learning import retrieve, unread_records


def call(memory: Memory, name: str, args: dict):
    if name == "r10_memory_status":
        return {"schema_version": 1, "can_execute": False,
                "unread": len(unread_records(memory)), "state": memory.state()}
    if name == "r10_memory_search":
        query = args.get("query")
        if not isinstance(query, str) or not query.strip() or len(query) > 1000:
            raise ValueError("query must have 1..1000 characters")
        return {"can_execute": False, "source": str(memory.tree_path),
                "text": retrieve(memory.tree(), query, budget=3000)}
    if name == "r10_memory_node":
        node = memory.tree().find(str(args.get("id", "")))
        return {"can_execute": False, "node": node.as_json() if node else None}
    raise ValueError("unknown read-only tool")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--memory", required=True, type=Path)
    memory = Memory(parser.parse_args().memory.resolve())
    tools = [
        {"name": "r10_memory_status", "description": "Read R10 memory health; no model or desktop action.",
         "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False}},
        {"name": "r10_memory_search", "description": "Retrieve relevant reference procedures; not execution or approval.",
         "inputSchema": {"type": "object", "properties": {"query": {"type": "string", "maxLength": 1000}}, "required": ["query"], "additionalProperties": False}},
        {"name": "r10_memory_node", "description": "Read one knowledge node by its source id.",
         "inputSchema": {"type": "object", "properties": {"id": {"type": "string"}}, "required": ["id"], "additionalProperties": False}}]
    for line in sys.stdin:
        try:
            request = json.loads(line)
            if "id" not in request:
                continue
            method = request.get("method")
            if method == "initialize":
                result = {"protocolVersion": "2024-11-05", "capabilities": {"tools": {}},
                          "serverInfo": {"name": "r10-memory-readonly", "version": "1.0.0"}}
            elif method == "tools/list":
                result = {"tools": tools}
            elif method == "tools/call":
                params = request.get("params", {})
                value = call(memory, params.get("name"), params.get("arguments", {}))
                result = {"content": [{"type": "text", "text": json.dumps(value, ensure_ascii=False)}]}
            elif method == "ping":
                result = {}
            else:
                raise ValueError("unsupported method")
            response = {"jsonrpc": "2.0", "id": request["id"], "result": result}
        except Exception as error:
            response = {"jsonrpc": "2.0", "id": locals().get("request", {}).get("id"),
                        "error": {"code": -32602, "message": str(error)}}
        print(json.dumps(response, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
