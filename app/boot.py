"""Entry point of the app: picks the newest checked version of the editor and runs it."""
import multiprocessing as mp
import os
import sys

if __name__ == "__main__":
    mp.freeze_support()
    here = os.path.dirname(os.path.abspath(__file__))
    sys.path.insert(0, here)
    import updater
    code = updater.choose(here)
    os.environ["SPEKTRA_MODELS"] = os.path.join(here, "models")
    os.environ["SPEKTRA_BUNDLE"] = os.path.abspath(os.path.join(here, "..", "..", ".."))
    if code != here:
        sys.path.remove(here)
        sys.path.insert(0, code)
        updater.mark_starting(code)
    print(f"Spektra Gallery AI {updater.read_version(code)}", flush=True)
    try:
        import server
        server.main()
    except Exception:
        import subprocess
        import traceback
        traceback.print_exc()
        subprocess.run(["osascript", "-e",
                        'display alert "Spektra Gallery AI stopped unexpectedly" message '
                        '"Open it again: if an update caused this, the previous version will be used. '
                        'Details are in ~/Library/Logs/SpektraGalleryAI.log"'])
        sys.exit(1)
