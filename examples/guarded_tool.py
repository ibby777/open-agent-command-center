"""Put your own tool behind the guard.

Run from the repository root after `oacc init`:
    PYTHONPATH=src python3 examples/guarded_tool.py
"""
from oacc.config import Workspace
from oacc.errors import ApprovalRequired, OaccError
from oacc.guard import CostEstimate
from oacc.runtime import Runtime


def send_newsletter(ctx):
    # Replace with the real side effect. ctx.params holds the exact approved parameters.
    print(f"(pretend) sending issue {ctx.params['issue']} to {ctx.params['list']}")
    ctx.report_cost(2)          # actual cost in cents
    return "sent"


def main():
    rt = Runtime.open(Workspace.resolve())
    params = {"list": "subscribers", "issue": 1}
    try:
        print(rt.guard.execute("content-lead", "send_external_message", params, send_newsletter,
                               estimate=CostEstimate("tools", 5)))
    except ApprovalRequired as exc:
        print(f"Needs the owner: oacc approvals approve {exc.approval_id}")
        print("Then call again with approval_id=... to run it once.")
    except OaccError as exc:
        print(f"Blocked: {exc}")
    finally:
        rt.close()


if __name__ == "__main__":
    main()
