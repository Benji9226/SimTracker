"""Start the dashboard:   python dashboard.py     (then open http://localhost:8765)"""
import sys

if __name__ == "__main__":
    if "--overlay" in sys.argv:                 # an overlay window that sits on top of the game (started from the dashboard's overlay buttons)
        from simtracker.overlay import OVERLAYS, run
        i = sys.argv.index("--overlay") + 1
        run(sys.argv[i] if i < len(sys.argv) and sys.argv[i] in OVERLAYS else "pedals")
    else:
        from simtracker.server import main
        main()
