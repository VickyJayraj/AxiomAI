import hashlib
from functools import lru_cache
from pathlib import Path

import boto3
from botocore.config import Config

from .config import settings


def digest(path: Path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def copy_bounded(source, target: Path, limit: int):
    amount = 0
    with target.open("wb") as result:
        while chunk := source.read(256 * 1024):
            amount += len(chunk)
            if amount > limit:
                raise ValueError("Object exceeds its allowed size")
            result.write(chunk)
    return amount


@lru_cache
def s3():
    cfg = settings()
    if cfg.s3_endpoint_url:
        return boto3.client(
            "s3", endpoint_url=cfg.s3_endpoint_url, region_name=cfg.s3_region,
            aws_access_key_id=cfg.s3_access_key_id.get_secret_value(),
            aws_secret_access_key=cfg.s3_secret_access_key.get_secret_value(),
            aws_session_token=cfg.s3_session_token.get_secret_value() or None,
            config=Config(request_checksum_calculation="when_required", response_checksum_validation="when_required"),
        )
    return boto3.client("s3")


def put(path: Path, key: str):
    config = settings()
    if config.bucket:
        with path.open("rb") as content:
            s3().put_object(Bucket=config.bucket, Key=key, Body=content, ContentLength=path.stat().st_size)
        return
    target = config.data_dir / key
    target.parent.mkdir(parents=True, exist_ok=True)
    with path.open("rb") as source:
        copy_bounded(source, target, path.stat().st_size)


def get(key: str, target: Path, limit: int, expected_sha: str):
    config = settings()
    if config.bucket:
        body = s3().get_object(Bucket=config.bucket, Key=key)["Body"]
        try:
            copy_bounded(body, target, limit)
        finally:
            body.close()
    else:
        with (config.data_dir / key).open("rb") as source:
            copy_bounded(source, target, limit)
    if digest(target) != expected_sha:
        raise ValueError("Stored object does not match its SHA-256 digest")


def delete(key: str | None):
    if not key:
        return
    config = settings()
    if config.bucket:
        s3().delete_object(Bucket=config.bucket, Key=key)
    else:
        (config.data_dir / key).unlink(missing_ok=True)
