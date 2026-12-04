"""Locating the MCP SDK's server class and image helper.

The official SDK has been documented under two namings --
``mcp.server.fastmcp.FastMCP`` and ``mcp.server.mcpserver.MCPServer`` -- so
importing one of them directly makes the whole server fail to start on the
other. Neither is worth betting the entry point on, and the failure would
look to a user like a broken install rather than a renamed class.

``Image`` is optional: if it cannot be found, snapshots fall back to
returning file paths rather than taking the server down with them.
"""

from __future__ import annotations

import importlib
from typing import Any

# Each entry is a module and the attribute its server class goes by there.
_CANDIDATES = (
    ("mcp.server.fastmcp", "FastMCP"),
    ("mcp.server.mcpserver", "MCPServer"),
    ("mcp.server", "FastMCP"),
    ("mcp.server", "MCPServer"),
    ("fastmcp", "FastMCP"),
)

_server_cls: Any = None
_image_cls: Any = None
_tried: list[str] = []

for _module_name, _attr in _CANDIDATES:
    try:
        _module = importlib.import_module(_module_name)
    except ImportError as exc:
        _tried.append(f"{_module_name}: {exc}")
        continue
    _found = getattr(_module, _attr, None)
    if _found is None:
        _tried.append(f"{_module_name}.{_attr}: not present")
        continue
    _server_cls = _found
    # The image helper usually sits beside the server class; it has also
    # lived in a utilities module.
    _image_cls = getattr(_module, "Image", None)
    if _image_cls is None:
        for _where in ("mcp.server.fastmcp.utilities.types",
                       "mcp.server.mcpserver.utilities.types",
                       "fastmcp.utilities.types"):
            try:
                _image_cls = getattr(
                    importlib.import_module(_where), "Image", None)
            except ImportError:
                continue
            if _image_cls is not None:
                break
    break

Image = _image_cls
SERVER_CLASS_NAME = (
    f"{_server_cls.__module__}.{_server_cls.__name__}" if _server_cls else None
)


def build_server(name: str) -> Any:
    """The MCP server object, whatever this SDK calls its class."""
    if _server_cls is None:
        raise ImportError(
            "could not find the MCP server class in the installed SDK. "
            "Install it with: pip install 'mcp>=1.2,<2'\n\nTried:\n"
            + "\n".join(f"  {line}" for line in _tried)
        )
    return _server_cls(name)


def images_supported() -> bool:
    return Image is not None
