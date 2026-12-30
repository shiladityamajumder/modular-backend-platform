"""Amazon S3, and the many services that speak the same language."""

import asyncio
from urllib.parse import urlsplit

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

from app.providers.storage.base import DOWNLOAD_SECONDS, UPLOAD_SECONDS, Upload, attachment


class S3:
    def __init__(
        self,
        bucket: str,
        region: str,
        access_key_id: str | None,
        secret_access_key: str | None,
        endpoint_url: str | None,
        public_url: str | None,
    ) -> None:
        self._bucket = bucket

        def client(url: str | None):  # type: ignore[no-untyped-def] # the type is very long
            return boto3.client(
                "s3",
                region_name=region,
                aws_access_key_id=access_key_id,
                aws_secret_access_key=secret_access_key,
                endpoint_url=url,
                config=Config(
                    signature_version="s3v4",
                    s3={"addressing_style": "path" if url else "virtual"},
                    connect_timeout=5,
                    read_timeout=20,
                ),
            )

        self._client = client(endpoint_url)
        # The signature covers the host name, so it has to be the one that browsers use.
        self._public = client(public_url) if public_url else self._client

    @property
    def upload_origin(self) -> str:
        address = urlsplit(self._sign("get_object", 1, Key="x"))
        return f"{address.scheme}://{address.netloc}"

    def _sign(self, operation: str, seconds: int, **parameters: object) -> str:
        url: str = self._public.generate_presigned_url(
            operation, Params={"Bucket": self._bucket, **parameters}, ExpiresIn=seconds
        )
        return url

    async def upload(self, key: str, size: int) -> Upload:
        # The browser sets Content-Length by itself, and the signature makes it binding.
        return Upload(self._sign("put_object", UPLOAD_SECONDS, Key=key, ContentLength=size), {})

    async def size(self, key: str) -> int | None:
        try:
            found = await asyncio.to_thread(self._client.head_object, Bucket=self._bucket, Key=key)
        except ClientError as error:
            if error.response["ResponseMetadata"]["HTTPStatusCode"] == 404:
                return None
            raise
        return int(found["ContentLength"])

    async def download(self, key: str, filename: str) -> str:
        return self._sign(
            "get_object",
            DOWNLOAD_SECONDS,
            Key=key,
            ResponseContentDisposition=attachment(filename),
            ResponseContentType="application/octet-stream",
        )

    async def delete(self, key: str) -> None:
        await asyncio.to_thread(self._client.delete_object, Bucket=self._bucket, Key=key)
