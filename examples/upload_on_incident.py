"""Ship every incident off the robot as soon as it is written.

Uploading manifests off-robot is what makes the hash chain useful against someone
deleting the newest incidents locally. This example uses S3 (``pip install boto3``),
but any HTTP endpoint works the same way.

    BUCKET=my-incidents python examples/upload_on_incident.py
"""

import os
import shutil
import tempfile
from pathlib import Path

from robot_blackbox import BlackBox, Threshold

BUCKET = os.environ.get("BUCKET")


def upload(folder: Path) -> None:
    archive = shutil.make_archive(str(Path(tempfile.gettempdir()) / folder.name), "zip", folder.parent, folder.name)
    if not BUCKET:
        print(f"[dry run] would upload {archive}")
        return
    import boto3  # imported lazily so the recorder never depends on it

    s3 = boto3.client("s3")
    # the manifest first: small, and the part an auditor needs to check the chain
    s3.upload_file(str(folder / "incident.json"), BUCKET, f"manifests/{folder.name}.json")
    s3.upload_file(archive, BUCKET, f"bundles/{folder.name}.zip")


# on_incident runs on the writer thread, never in your control loop. Exceptions are logged, not raised.
bb = BlackBox(robot={"id": "amr-7"}, pre_seconds=5, post_seconds=1, on_incident=upload)
bb.add_trigger(Threshold("hit", "/bumper", field="pressed", op=">", value=0.5, category="collision"))
for i in range(800):
    bb.log("/bumper", {"pressed": 1.0 if i == 600 else 0.0}, t=1_765_000_000 + i / 100)
bb.close()
