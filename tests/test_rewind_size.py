"""/rewind forgets the size of the chat it cut back.

The last reply's token count stayed on the books after a rewind. Out of a nearly full chat that left the meter on
the old percentage, and the next message "compacted" a chat of a few messages (or said there was nothing older to
squash), because the stale count was still past the auto-compact line."""
import asyncio


def test_a_rewind_out_of_a_nearly_full_chat_does_not_keep_the_old_size(tmp_path, monkeypatch):
    (tmp_path / "config.yaml").write_text(
        'default_seat: a\nseats:\n  a:\n    label: "V100"\n    url: "http://127.0.0.1:9/v1"\neffects: "off"\n'
        'predict: false\nlearn: false\n')
    monkeypatch.setenv("AUTOGOD_HOME", str(tmp_path))
    monkeypatch.setenv("AUTOGOD_CONFIG", str(tmp_path / "config.yaml"))
    from autogod_code.ui.app import CodeApp

    async def run():
        app = CodeApp()
        async with app.run_test(size=(140, 44)) as pilot:
            await pilot.pause(0.5)
            a = app.agent
            for i in range(150):
                a.session.add({"role": "user", "content": f"question {i}"})
                a.session.add({"role": "assistant", "content": f"answer {i}"})
            a.stats.n_ctx, a.stats.ctx_used, a.stats.ctx_msgs = 131072, 110_000, 300    # 84% full, as the last reply counted it
            before = a._used_now()
            await app.rewind_to({"i": 4, "text": "question 2"})
            await pilot.pause(0.3)
            sent = []

            async def complete(seat, body):          # a compact would ask the model for a summary
                sent.append(body)
                return "SUMMARY", {}

            a.client.complete = complete
            await a._auto_compact()
            return before, a._used_now(), len(a.session.messages), sent

    before, after, left, sent = asyncio.run(run())
    assert before == 110_000
    assert left == 4
    assert after == 0                      # a guess again until the next reply counts it (the meter shows ~N%)
    assert sent == []                      # and no compact of a 4-message chat
