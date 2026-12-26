"""Reproducible in-process hot-path timings. No phone, network or ADB."""

import argparse
import json
from pathlib import Path
import statistics
import sys
from time import perf_counter_ns


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--root", type=Path, default=Path(__file__).resolve().parents[1]
    )
    args = parser.parse_args()
    sys.path.insert(0, str(args.root.resolve()))
    from Agent_Mobile.agent import Agent
    from Agent_Mobile.demo import Demo
    from Agent_Mobile.steps import Step

    agent = Agent(Demo())
    try:
        view = agent.run(app="demo.notes")["view"]
        nodes = []
        for i in range(250):
            for j, txt in enumerate((f"项目编号{i:03}", "查看详情")):
                nodes.append(
                    dict(
                        key=f"r.{i}.{j}-key",
                        path=f"r.{i}.{j}",
                        role="Button" if j else "TextView",
                        text=txt,
                        desc="",
                        id=f"demo.notes:id/{'button' if j else 'title'}",
                        click=bool(j),
                        bounds=[1, 1, 100, 100],
                        enabled=True,
                    )
                )
        agent.e.raw["nodes"] = nodes

        def search():
            result = agent.inspect(view=view, query="编号249")
            assert [n["ref"] for n in result["page"]["nodes"]] == [499]

        def schema():
            result = agent.find(query="输入文字", schema=True, limit=1)
            assert result["items"][0]["schema"]["required"] == ["value"]

        def resolve_error():
            r = agent._report(error, plan, None)
            assert r["remaining"] == 247 and [n["near"] for n in r["candidates"]] == [
                f"项目编号{i:03}" for i in range(3)
            ]

        error = dict(
            ok=False,
            session_active=True,
            reason="Ambiguous target.",
            stopped_at=1,
            last_input="no",
            metrics=dict(inputs_confirmed=0),
        )
        plan = [Step(op="tap", text="查看详情")]

        def timing(call, n):
            call()
            samples = []
            for _ in range(n):
                before = perf_counter_ns()
                call()
                samples.append((perf_counter_ns() - before) / 1000)
            return dict(median_us=round(statistics.median(samples), 2), n=n)

        print(
            json.dumps(
                dict(
                    search=timing(search, 200),
                    ambiguity=timing(resolve_error, 25),
                    schema=timing(schema, 50),
                )
            )
        )
    finally:
        agent.close()


if __name__ == "__main__":
    main()
