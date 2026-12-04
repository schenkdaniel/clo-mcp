"""The MCP entry point: does it import, and do its tools build?

This file exists because of a bug it would have caught. The server imported
``FastMCP`` from ``mcp.server.fastmcp``, which is where the 1.x SDK keeps it.
The 2.x SDK renamed the class to ``MCPServer`` and moved it to
``mcp.server.mcpserver``, so against a current SDK the server died at import
with a bare ImportError -- which to a user looks like a broken install rather
than a renamed class. Nothing else in the suite touched this module, because
everything else is deliberately testable without the SDK.

Skipped when the SDK is absent, so the rest of the suite still runs anywhere.
"""

import json
import sys, os

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import pytest

pytest.importorskip("mcp", reason="the MCP SDK is not installed here")

from clo_mcp import _sdk

EXPECTED_TOOLS = {
    "clo_status", "clo_bridge_setup", "clo_library", "clo_open_library_item",
    "clo_scene", "clo_measure", "clo_plan_fit_change",
    "clo_plan_garment_change", "clo_draft_garment", "clo_redraft",
    "clo_build_garment", "clo_vocabulary", "clo_history", "clo_undo",
    "clo_draft_block", "clo_apply_plan",
    "clo_checkpoint", "clo_load_avatar",
    "clo_avatars",
    "clo_timer_health",
    "clo_set_fabric",
    "clo_add_internal_shape",
    "clo_unstick",
    "clo_restore", "clo_simulate", "clo_look",
    "clo_api_search", "clo_run_python",
}


def _schema(tool):
    """The input schema, under whichever name this SDK uses.

    1.x calls it inputSchema, 2.x input_schema.
    """
    for attr in ("input_schema", "inputSchema"):
        got = getattr(tool, attr, None)
        if got is not None:
            return got
    raise AssertionError(f"{tool.name} exposes no input schema")


@pytest.fixture(scope="module")
def tools():
    import asyncio

    import clo_mcp.server as srv

    return asyncio.run(srv.mcp.list_tools())


def test_the_sdk_shim_found_a_server_class():
    assert _sdk.SERVER_CLASS_NAME, "no MCP server class found in this SDK"
    assert _sdk.build_server("probe") is not None


def test_the_server_module_imports():
    """The regression test for the renamed class."""
    import clo_mcp.server as srv

    assert srv.mcp is not None
    assert srv.session is not None


def test_every_tool_is_registered(tools):
    assert {t.name for t in tools} == EXPECTED_TOOLS


def test_every_tool_has_a_serialisable_schema(tools):
    for tool in tools:
        schema = _schema(tool)
        json.dumps(schema)  # raises if the SDK built something unencodable
        assert schema.get("type") == "object", tool.name


def test_every_tool_is_described(tools):
    """Descriptions are how the model picks a tool, so an empty one is a bug."""
    for tool in tools:
        assert tool.description and len(tool.description.strip()) > 40, tool.name


def test_required_parameters_are_what_the_docs_promise(tools):
    by_name = {t.name: _schema(t) for t in tools}
    assert by_name["clo_plan_fit_change"]["required"] == ["pieces", "delta_mm"]
    assert by_name["clo_apply_plan"]["required"] == ["plan_id"]
    assert by_name["clo_draft_block"]["required"] == ["kind"]
    assert by_name["clo_run_python"]["required"] == ["source"]
    # Everything about these is optional, so they can be called cold.
    for name in ("clo_status", "clo_library", "clo_bridge_setup"):
        assert not by_name[name].get("required")


def test_the_compound_tool_exposes_the_silhouette_controls(tools):
    props = _schema(next(t for t in tools if t.name == "clo_plan_garment_change"))
    names = set(props["properties"])
    assert {"width_delta_mm", "silhouette", "silhouette_delta_mm",
            "rise_delta_mm", "length_delta_mm",
            "waist_y", "crotch_y", "knee_y"} <= names


def test_snapshots_can_be_returned_inline(tools):
    """A client with no filesystem tool, such as Claude Desktop, can only use
    a snapshot if the pixels come back in the reply."""
    assert _sdk.images_supported(), (
        "no Image helper found; clo_look would fall back to paths"
    )


def test_a_tool_error_comes_back_as_data_not_an_exception():
    """The bridge is not running in the test environment, so this exercises
    the guard every tool is wrapped in."""
    import clo_mcp.server as srv

    out = srv.clo_status()
    assert isinstance(out, dict)
    assert out.get("connected") is False
    assert "reason" in out


def test_look_degrades_to_paths_when_the_sdk_has_no_image(monkeypatch):
    import clo_mcp.server as srv

    monkeypatch.setattr(srv, "Image", None)
    out = srv._with_images({"images": [{"path": "/tmp/x.png", "exists": True}]})
    assert isinstance(out, dict)
    assert out["inlined"] == 0
    assert "no image helper" in out["note"]
