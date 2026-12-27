"""The "in the area" object in S3 (sizeup/responders.py AreaBlob): one object, overwritten, in a bucket that keeps no
old versions. SIZEUP_AREA_BUCKET names it; with none the hub has no in-the-area. It is not used while the bucket keeps
versions, or when that can't be asked."""
from __future__ import annotations

from sizeup.responders import BlobChanged

KEY = "area/current.json"


class S3AreaBlob:
    def __init__(self, bucket: str, client=None):
        self.bucket, self._client, self._checked = bucket, client, False

    def _s3(self):
        if self._client is None:
            import boto3
            from botocore.config import Config
            # short: a phone waits on its own report, and a store that is down must not hold the hub's look up
            self._client = boto3.client("s3", config=Config(connect_timeout=2, read_timeout=3, retries={"max_attempts": 2}))
        if not self._checked:
            if self._client.get_bucket_versioning(Bucket=self.bucket).get("Status") in ("Enabled", "Suspended"):     # (suspended still has old ones)
                raise RuntimeError("the bucket keeps old versions")
            self._checked = True
        return self._client

    def get(self) -> tuple[bytes | None, str | None]:
        s3 = self._s3()
        try:
            r = s3.get_object(Bucket=self.bucket, Key=KEY)
        except Exception as e:  # noqa: BLE001
            if _code(e) in ("NoSuchKey", "404"):
                return None, None
            raise
        return r["Body"].read(), r["ETag"]

    def put(self, data: bytes, tag: str | None) -> str:
        only = {"IfNoneMatch": "*"} if tag is None else {"IfMatch": tag}
        try:
            return self._s3().put_object(Bucket=self.bucket, Key=KEY, Body=data, ContentType="application/json", **only)["ETag"]
        except Exception as e:  # noqa: BLE001
            if _code(e) in ("PreconditionFailed", "ConditionalRequestConflict", "NoSuchKey", "412", "409"):
                raise BlobChanged() from None
            raise


def _code(e: Exception) -> str:
    return str((getattr(e, "response", None) or {}).get("Error", {}).get("Code", ""))
