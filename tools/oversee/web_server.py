"""Run the local Oversee web interface."""
import argparse
from .web import create_app

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", default="run.sqlite")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    create_app(args.db).run(host="127.0.0.1", port=args.port, debug=False, use_reloader=False, threaded=True)

if __name__ == "__main__":
    main()
