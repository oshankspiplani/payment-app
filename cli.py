
import argparse
import sys
from agent import Agent, State


def main():
    parser = argparse.ArgumentParser(description="Payment Collection Agent")
    parser.add_argument(
        "--session", "-s",
        help="Resume an existing session by ID",
        default=None,
    )
    args = parser.parse_args()

    print("=" * 60)
    print("  Payment Collection Agent  (type 'quit' to exit)")
    print("=" * 60)

    agent = Agent(session_id=args.session)
    print(f"  Session ID: {agent.session_id}")
    if args.session:
        print("  ↩  Resuming saved session")
    else:
        print(f"  💡 To resume if interrupted: python cli.py --session {agent.session_id}")
    print("=" * 60)
    print()


    result = agent.next("hello")
    print(f"Agent: {result['message']}\n")

    while True:
        try:
            user_input = input("You: ").strip()
        except (EOFError, KeyboardInterrupt):
            print(f"\n\nSession saved. Resume with:\n  python cli.py --session {agent.session_id}")
            sys.exit(0)

        if user_input.lower() in ("quit", "exit", "q"):
            print(f"Session saved. Resume with:\n  python cli.py --session {agent.session_id}")
            sys.exit(0)

        if not user_input:
            continue

        result = agent.next(user_input)
        msg = result["message"]


        if msg == "GOODBYE":
            print("\nAgent: Thank you for using our payment service. Goodbye! 👋\n")
            sys.exit(0)

        print(f"\nAgent: {msg}\n")

        if agent.state == State.DONE:
            sys.exit(0)


if __name__ == "__main__":
    main()
