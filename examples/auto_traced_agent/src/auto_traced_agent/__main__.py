import argparse
import sys

from ai_agent_debugger_sdk import init
from dotenv import find_dotenv, load_dotenv

from .agent import build_agent
from .models import SCENARIOS, live, scripted


def main(argv=None):
    # First: it may hold the endpoint and key that init() reads. The shell wins.
    load_dotenv(find_dotenv(usecwd=True), override=False, encoding="utf-8")
    parser = argparse.ArgumentParser(prog="auto_traced_agent")
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="a controlled run: scripted model, no network, no key")
    run.add_argument("scenario", choices=SCENARIOS)
    ask = commands.add_parser("ask", help="call the real model (needs ANTHROPIC_API_KEY)")
    ask.add_argument("question")
    args = parser.parse_args(argv)
    swallow_timeouts = False
    if args.command == "run":
        question, model = scripted(args.scenario)
        swallow_timeouts = args.scenario == "swallowed"
    else:
        question, model = args.question, live()

    debugger = init("auto-traced-agent")
    agent = build_agent(model, swallow_timeouts=swallow_timeouts)
    try:
        with debugger.run("refund-agent"):
            state = agent.invoke({"messages": [("user", question)]})
    except Exception as error:  # noqa: BLE001 - reported, and the exit code says so
        print(f"The run failed: {type(error).__name__}: {error}", file=sys.stderr)
        return 1
    print(state["messages"][-1].text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
