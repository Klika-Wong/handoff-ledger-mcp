"""Offline three-peer exercise. No host executable or provider is invoked."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import tempfile
import threading

from handoff_ledger_mcp import Exchange, team

ROSTER = [dict(id=name, host="codex", model="offline-" + name) for name in ("alpha", "beta", "gamma")]
GOAL = "Produce the integers 1, 2 and 3 independently and check that their sum is 6."


def answer(packet, _schema):
    """Deterministic synthetic text evidence, not a model or executed generated code."""
    phase, actor = packet["phase"], packet["you"]
    if phase == "propose":
        return dict(contract="Each peer produces its integer; alpha + beta + gamma must equal 6.",
                    tasks=[dict(id=p["id"], work=f"Produce integer {i}", accept=f"Exactly {i}")
                           for i, p in enumerate(ROSTER, 1)],
                    claim=[actor], request="Each peer claims the task matching its peer ID.")
    if phase == "claim":
        return dict(claim=[actor], request="Produce your assigned integer.", alternative="")
    if phase == "build":
        values = {"alpha": "1", "beta": "2", "gamma": "3"}
        return dict(items=[dict(id=k, artifact=values[k],
                                evidence=f"Expected integer: {values[k]}; assembled sum: 1+2+3=6.")
                           for k in packet["required"]])
    return dict(reviews=[dict(id=k, quote=packet["board"]["work"][k]["artifact"],
                             decision="accept", reason="Integer matches its task; 1+2+3=6.")
                        for k in packet["required"]])


def main():
    with tempfile.TemporaryDirectory(prefix="ledger-roster-demo-") as root:
        ex = Exchange(Path(root).resolve())
        inputs = (GOAL, 12, 200000)
        calls = []
        lock = threading.Lock()

        def factory(_project, host, model):
            assert host == "codex" and model.startswith("offline-")
            def respond(packet, schema):
                with lock:
                    calls.append((packet["phase"], packet["you"]))
                return answer(packet, schema)
            return respond

        run = team.create(ex, *inputs, roster=ROSTER)
        done = team.run(ex, run, *inputs, roster=ROSTER, factory=factory)
        assert done["board"]["phase"] == "peer_reviewed"
        assert len(calls) == len(set(calls)) == done["budget"]["used"] == 9
        assert all(r["reviewer"] != done["board"]["work"][r["id"]]["author"]
                   for r in done["board"]["reviews"])
        departed = team.unavailable(ex, run, "gamma", "Synthetic peer has finished and disconnected.")
        assert departed["board"]["availability"]["gamma"] == "unavailable"
        assert departed["board"]["phase"] == "peer_reviewed"

        capped = team.create(ex, GOAL, 5, 200000, roster=ROSTER)
        limited = team.run(ex, capped, GOAL, 5, 200000, roster=ROSTER, factory=factory)
        assert (limited["budget"]["state"], limited["budget"]["used"]) == ("budget", 3)
        char_capped = team.create(ex, GOAL, 12, 1, roster=ROSTER)
        char_limited = team.run(ex, char_capped, GOAL, 12, 1, roster=ROSTER, factory=factory)
        assert (char_limited["budget"]["state"], char_limited["budget"]["used"]) == ("budget", 0)

        manual = team.create(ex, *inputs, roster=ROSTER, manual=True)
        proposer = team.read(ex, manual)["board"]["proposer"]
        packet = team.read(ex, manual, proposer)["turn"]
        barrier = threading.Barrier(2)
        def claim(_):
            connection = Exchange(ex.project)
            barrier.wait(timeout=5)
            try:
                team.submit(connection, manual, proposer, 1, answer(packet, ""))
                return 1
            except ValueError:
                return 0
        with ThreadPoolExecutor(2) as pool:
            winners = sum(pool.map(claim, range(2)))
        assert winners == 1 and team.read(ex, manual)["budget"]["used"] == 1
        left = team.unavailable(ex, manual, "gamma", "Synthetic peer leaves.", leaving=True)
        assert left["board"]["phase"] == "needs_operator"

        missing = team.create(ex, *inputs, roster=ROSTER)
        attempts = []
        def disappear(packet, _schema):
            attempts.append(packet["you"])
            raise TimeoutError("Synthetic disconnected peer")
        try:
            team.run(ex, missing, *inputs, roster=ROSTER, factory=lambda *_: disappear)
        except TimeoutError:
            pass
        stopped = team.run(ex, missing, *inputs, roster=ROSTER, factory=factory)
        assert len(attempts) == stopped["budget"]["used"] == 1
        assert stopped["board"]["phase"] == "needs_operator"
        print(json.dumps(dict(peers=3, completed_calls=9, capped_calls=3, concurrent_winners=winners,
                              char_capped_calls=0, missing_peer_attempts=len(attempts),
                              provider_calls=0), sort_keys=True))


if __name__ == "__main__":
    main()
