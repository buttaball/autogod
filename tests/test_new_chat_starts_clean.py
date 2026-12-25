"""A new or resumed chat does not inherit the last chat's plan.

/new and /resume reset the per-chat state but left tools.todos behind. The next chat then got
"[plan] Your plan still has open steps" nudges about a plan it never made. A resumed chat gets its own plan back, the one its history shows."""
import asyncio
import json

OPEN = [{"text": "read the code", "status": "done"}, {"text": "build it", "status": "in_progress"}]


def _app(tmp_path, monkeypatch):
    (tmp_path / "config.yaml").write_text(
        'default_seat: a\nseats:\n  a:\n    label: "V100"\n    url: "http://127.0.0.1:9/v1"\neffects: "off"\n'
        'predict: false\nlearn: false\n')
    monkeypatch.setenv("AUTOGOD_HOME", str(tmp_path))
    monkeypatch.setenv("AUTOGOD_CONFIG", str(tmp_path / "config.yaml"))
    from autogod_code.ui.app import CodeApp
    return CodeApp()


def test_new_drops_the_old_plan(tmp_path, monkeypatch):
    async def run():
        app = _app(tmp_path, monkeypatch)
        async with app.run_test(size=(140, 44)) as pilot:
            await pilot.pause(0.5)
            t = app.agent.tools
            t.todos = [dict(x) for x in OPEN]
            assert app.agent._plan_open()
            await app.new_conversation()
            await pilot.pause(0.3)
            r = await t.run("todo", json.dumps({"steps": [{"text": "a fresh plan", "status": "pending"}]}))
            return r.ok, t.todos, app.agent._plan_open()

    ok, todos, plan_open = asyncio.run(run())
    assert ok                    # todo works again in the new chat
    assert todos == [{"text": "a fresh plan", "status": "pending"}] and plan_open


def test_new_chat_has_no_plan_to_be_nudged_about(tmp_path, monkeypatch):
    async def run():
        app = _app(tmp_path, monkeypatch)
        async with app.run_test(size=(140, 44)) as pilot:
            await pilot.pause(0.5)
            app.agent.tools.todos = [dict(x) for x in OPEN]
            assert app.agent._plan_open()
            await app.new_conversation()
            await pilot.pause(0.3)
            return app.agent.tools.todos, app.agent._plan_open()

    assert asyncio.run(run()) == ([], False)


def test_a_resumed_chat_gets_its_own_plan_back(tmp_path, monkeypatch):
    async def run():
        app = _app(tmp_path, monkeypatch)
        async with app.run_test(size=(140, 44)) as pilot:
            await pilot.pause(0.5)
            a = app.agent
            a.session.add({"role": "user", "content": "do the thing"})
            a.session.add({"role": "assistant", "content": "", "tool_calls": [
                {"id": "t1", "type": "function", "function": {"name": "todo", "arguments": json.dumps({"steps": OPEN})}}]})
            a.session.add({"role": "tool", "tool_call_id": "t1", "content": "Plan updated: 1/2 done."})
            first = a.session.path
            await app.new_conversation()
            a.tools.todos = [{"text": "another chat's step", "status": "pending"}]
            await app.load_session(first)
            await pilot.pause(0.4)
            return app.steps, a.tools.todos

    steps, todos = asyncio.run(run())
    assert [s["text"] for s in steps] == ["read the code", "build it"]
    assert todos == steps                           # the brain is held to the plan on screen, not the other chat's
