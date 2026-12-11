"""Read the current hand-pointer frame from the running desktop launcher."""
import argparse
import json
import time
from urllib.error import URLError
from urllib.request import ProxyHandler, build_opener


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    url = "http://127.0.0.1:{}/api/v1/frame".format(args.port)
    # Loopback traffic must reach the launcher even on a machine with a system proxy.
    client = build_opener(ProxyHandler({}))
    previous = None
    while True:
        with client.open(url, timeout=3) as response:
            state = json.load(response)
        marker = state["sequence"], state["status"]
        if marker != previous:
            previous = marker
            frame = state["frame"]
            if state["status"] != "tracking":
                print(state["status"], flush=True)
            elif frame["pointer"]:
                pointer = frame["pointer"]
                tip = pointer["tip"]
                print("{} x={:.3f} y={:.3f}".format(
                    pointer["handedness"], tip["x"], tip["y"]), flush=True)
            else:
                print("{} hand(s), no pointing gesture".format(len(frame["hands"])), flush=True)
        if args.once:
            return
        time.sleep(0.12)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
    except (URLError, OSError) as exc:
        raise SystemExit("Cannot read the launcher. Check that it is running and the port matches. " + str(exc))
