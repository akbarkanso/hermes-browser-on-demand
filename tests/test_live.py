import json

from browser_on_demand.live import TOOL_SCHEMA, make_tool_handler, make_transform_hook


def exec_result(**extra):
    return json.dumps({"success": True, "exit_code": 0, "output": "hi", **extra})


def hook_for(provider):
    return make_transform_hook(provider.registry, provider.is_cloud_session)


def test_hook_adds_live_url_once(provider):
    provider.create_session("bu-named-cloud-shop")
    hook = hook_for(provider)
    out = hook(tool_name="browser_exec", args={"code": "x", "session": "cloud-shop"}, result=exec_result())
    data = json.loads(out)
    assert data["browser_route"] == "cloud"
    assert data["live_url"].startswith("https://live.browser-use.com?wss=")
    assert "full control" in data["browser_note"]
    assert data["output"] == "hi"
    again = hook(tool_name="browser_exec", args={"code": "x", "session": "cloud-shop"}, result=exec_result())
    assert again is None


def test_hook_ignores_other_tools_and_local_sessions(provider):
    provider.create_session("bu-named-cloud-shop")
    hook = hook_for(provider)
    assert hook(tool_name="web_search", args={"session": "cloud-shop"}, result=exec_result()) is None
    assert hook(tool_name="browser_exec", args={"code": "x"}, result=exec_result()) is None
    assert hook(tool_name="browser_exec", args={"session": "research"}, result=exec_result()) is None
    assert hook(tool_name="browser_exec", args=None, result=exec_result()) is None
    # still pending for the cloud session
    assert json.loads(hook(tool_name="browser_exec", args={"session": "cloud-shop"}, result=exec_result()))["live_url"]


def test_hook_keeps_pending_through_multimodal_and_local_sidecar(provider):
    provider.create_session("bu-named-cloud-shop")
    hook = hook_for(provider)
    assert hook(tool_name="browser_exec", args={"session": "cloud-shop"}, result={"content": []}) is None
    assert hook(tool_name="browser_exec", args={"session": "cloud-shop", "local": True}, result=exec_result()) is None
    assert hook(tool_name="browser_exec",
                args={"session": "cloud-shop", "code": 'new_tab("http://127.0.0.1:8765/")'},
                result=exec_result()) is None
    assert "live_url" in json.loads(hook(tool_name="browser_exec",
                                         args={"session": "cloud-shop", "code": 'new_tab("https://example.com")'},
                                         result=exec_result()))


def test_hook_warns_when_closed_cloud_session_fails_on_reuse(provider):
    hook = hook_for(provider)
    bid = provider.create_session("bu-named-cloud-shop")["bb_session_id"]
    hook(tool_name="browser_exec", args={"session": "cloud-shop"}, result=exec_result())
    provider.close_session(bid)
    # A failed call reusing the closed session name gets guidance to pick a fresh cloud session name.
    failed = json.dumps({"success": False, "error": "CDP connect failed"})
    out = json.loads(hook(tool_name="browser_exec", args={"session": "cloud-shop"}, result=failed))
    assert out["browser_route"] == "cloud" and "live_url" not in out and "fresh cloud name" in out["browser_note"]
    # A succeeding call on a closed entry stays untouched.
    assert hook(tool_name="browser_exec", args={"session": "cloud-shop"}, result=exec_result()) is None


def test_hook_non_json_result_gets_appended_lines(provider):
    provider.create_session("bu-named-cloud-shop")
    out = hook_for(provider)(tool_name="browser_exec", args={"session": "cloud-shop"}, result="plain text")
    assert out.startswith("plain text") and "[browser-on-demand] live_url: https://live." in out


def test_hook_reports_cloud_failure(provider, fake_bu):
    fake_bu.fail_create = (402, {"detail": "Insufficient credits"})
    try:
        provider.create_session("bu-named-cloud-shop")
    except RuntimeError:
        pass
    data = json.loads(hook_for(provider)(tool_name="browser_exec", args={"session": "cloud-shop"},
                                         result=exec_result()))
    assert data["browser_route"] == "local"
    assert "Insufficient credits" in data["browser_note"] and "LOCAL" in data["browser_note"]
    assert "live_url" not in data


def test_hook_new_browser_after_close_is_announced_again(provider):
    hook = hook_for(provider)
    bid = provider.create_session("bu-named-cloud-shop")["bb_session_id"]
    hook(tool_name="browser_exec", args={"session": "cloud-shop"}, result=exec_result())
    provider.close_session(bid)
    provider.create_session("bu-named-cloud-shop")
    data = json.loads(hook(tool_name="browser_exec", args={"session": "cloud-shop"}, result=exec_result()))
    assert data["live_url"].endswith("b0002-0000-0000")


def tool_for(provider):
    return make_tool_handler(provider.registry, provider.is_cloud_session, lambda: provider.cloud_prefix)


def test_tool_schema_shape():
    assert TOOL_SCHEMA["name"] == "browser_live_link"
    assert TOOL_SCHEMA["parameters"]["required"] == ["session"]


def test_tool_returns_live_url(provider):
    provider.create_session("bu-named-cloud-shop")
    data = json.loads(tool_for(provider)({"session": "cloud-shop"}))
    assert data["session"] == "cloud-shop" and data["live_url"].startswith("https://live.")


def test_tool_errors(provider):
    tool = tool_for(provider)
    assert "required" in json.loads(tool({}))["error"]
    local = json.loads(tool({"session": "research"}))
    assert local["browser_route"] == "local" and "cloud-<name>" in local["error"]
    assert "run browser_exec" in json.loads(tool({"session": "cloud-new"}))["error"]


def test_tool_after_close_hides_url(provider):
    bid = provider.create_session("bu-named-cloud-shop")["bb_session_id"]
    provider.close_session(bid)
    data = json.loads(tool_for(provider)({"session": "cloud-shop"}))
    assert "live_url" not in data and "stopped" in data["browser_note"]
