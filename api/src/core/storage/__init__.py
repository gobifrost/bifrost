"""The application entry point for configured object storage."""

from collections.abc import AsyncIterator, Hashable
from contextlib import AsyncExitStack, asynccontextmanager

from src.config import Settings
from src.core.storage.contracts import ObjectPage, ObjectRead, ObjectStore, PageCursor, StorageError, SyncObjectStore, WorkspaceMirror


def storage_configured(settings: Settings) -> bool:
    return settings.storage_configured


def storage_identity(settings: Settings) -> Hashable:
    """Connection-cache identity; never log this credential-bearing value."""
    if settings.object_storage_provider == "azure_blob":
        return (
            "azure_blob",
            settings.azure_blob_account_url, settings.azure_blob_container,
            settings.azure_blob_account_name, settings.azure_blob_auth,
            settings.azure_blob_account_key,
            settings.azure_blob_managed_identity_client_id,
        )
    return (
        "s3",
        settings.s3_endpoint_url, settings.s3_bucket, settings.s3_access_key,
        settings.s3_secret_key, settings.s3_region, settings.s3_public_endpoint_url,
        settings.s3_multipart_copy_mode,
    )


def object_store(settings: Settings) -> ObjectStore:
    if settings.object_storage_provider == "azure_blob":
        from src.core.storage.azure import AzureObjectStore

        return AzureObjectStore.from_settings(settings)
    from src.core.storage.s3 import S3ObjectStore

    return S3ObjectStore.from_settings(settings)


async def object_pages(
    store: ObjectStore, prefix: str = "", *, delimiter: str | None = None, limit: int = 1000,
) -> AsyncIterator[ObjectPage]:
    cursor: PageCursor | None = None
    seen: set[PageCursor] = set()
    while True:
        page = await store.list_page(prefix, delimiter=delimiter, cursor=cursor, limit=limit)
        if page.next_cursor is not None and page.next_cursor in seen:
            raise StorageError("backend_error", provider_code="RepeatedPageCursor")
        yield page
        cursor = page.next_cursor
        if cursor is None:
            return
        seen.add(cursor)


@asynccontextmanager
async def optional_read(store: ObjectStore, key: str) -> AsyncIterator[ObjectRead | None]:
    """Only initial confirmed absence is optional; body/consumer errors propagate."""
    async with AsyncExitStack() as stack:
        read: ObjectRead | None
        try:
            read = await stack.enter_async_context(store.open_read(key))
        except StorageError as error:
            if error.kind != "not_found":
                raise
            read = None
        yield read


def sync_object_store(settings: Settings) -> SyncObjectStore:
    if settings.object_storage_provider == "azure_blob":
        from src.core.storage.azure import SyncAzureObjectStore

        return SyncAzureObjectStore(
            settings.azure_blob_container or "", settings,
        )
    from src.core.storage.s3 import SyncS3ObjectStore

    return SyncS3ObjectStore.from_settings(settings)


def workspace_mirror(settings: Settings) -> WorkspaceMirror:
    if settings.object_storage_provider == "azure_blob":
        from src.core.storage.azure_mirror import AzureWorkspaceMirror

        return AzureWorkspaceMirror(settings)
    from src.core.storage.s3_mirror import S3WorkspaceMirror

    return S3WorkspaceMirror(settings)


def share_storage_clients() -> None:
    """Let object stores on the running event loop share their client.

    A service calls this from its own long-lived loop and calls
    ``close_shared_storage_clients`` before that loop ends. The S3 pool
    shares on the first loop that uses it; the Azure Blob client shares only
    on a loop registered here."""
    from src.core.storage.azure import share_azure_client_on_this_loop

    share_azure_client_on_this_loop()


async def close_shared_storage_clients() -> None:
    """Drain the shared S3 pool and the shared Azure Blob client."""
    from src.core.s3_transport import close_shared_s3_client
    from src.core.storage.azure import close_shared_azure_client

    try:
        await close_shared_s3_client()
    finally:
        await close_shared_azure_client()
