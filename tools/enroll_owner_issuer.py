"""Owner-controlled, explicit enrollment; never invoked by a posting request.

Do not run for a real key until the owner independently confirms both digests.
Existing enrollment is never overwritten or automatically repaired.
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from r10.publisher.owner_receipt import startup_issuer
from r10.publisher.store import Store


def main():
    issuer = startup_issuer(sys.argv[1:])
    if issuer is None:
        raise SystemExit("explicit owner key, digest, review and company are required")
    Store().owner_ledger.enroll(issuer)
    print("owner ledger enrolled; receiver was not started; no publication")


if __name__ == "__main__": main()
