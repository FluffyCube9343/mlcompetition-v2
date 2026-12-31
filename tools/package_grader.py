"""Build the grader's zip straight from the files where they are. Used by deploy.sh.

    python3 tools/package_grader.py OUTPUT.zip LIBRARY_FOLDER
"""
import json
import pathlib
import sys
import zipfile

import config

settings = config.load()
root, libraries = config.ROOT, pathlib.Path(sys.argv[2])
with zipfile.ZipFile(sys.argv[1], "w", zipfile.ZIP_DEFLATED) as z:
    z.write(root / "grader-lambda/lambda_function.py", "lambda_function.py")
    z.write(root / settings["scoring"]["script"], "score.py")
    z.writestr("competition.json", json.dumps(settings))
    for folder, prefix in ((root / "private", "private/"), (libraries, "")):
        for f in sorted(folder.rglob("*")) if folder.is_dir() else []:
            if f.is_file() and f.name != ".DS_Store" and "__pycache__" not in f.parts:
                z.write(f, prefix + f.relative_to(folder).as_posix())
