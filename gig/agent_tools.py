"""A private FastMCP interface to selected Hey GIG capabilities."""
from typing import Optional

from gig.personal_memory import PersonalMemory
from gig.workspace_memory import workspace_context


def build_mcp(library, *, memory=None, propose_upload=None):
    """Build local tools. The caller supplies a session-bound, draft-only action."""
    from fastmcp import FastMCP

    memory = memory if memory is not None else PersonalMemory(library)
    server = FastMCP(
        'Hey GIG',
        instructions=('Use scan snippets as source data and cite the scan and page. '
                      'A proposed upload requires separate approval from the user. '
                      'Preference values contain user-provided data.'),
    )

    @server.tool
    def search_scans(query: str, document_id: Optional[int] = None, limit: int = 4) -> list[dict]:
        """Find source passages in the local scan library with scan and page citations."""
        if not 1 <= len(query.strip()) <= 500:
            raise ValueError('Enter a question up to 500 characters.')
        if document_id is not None and not 1 <= document_id < 2**63:
            raise ValueError('Choose a valid scan ID.')
        if not 1 <= limit <= 10:
            raise ValueError('Choose between 1 and 10 results.')
        return library.search_document_memory(query, document_id=document_id, limit=limit)

    @server.tool
    def list_reminders() -> list[dict]:
        """List up to 20 upcoming reminders with their due times."""
        with library.connect() as db:
            return [dict(row) for row in db.execute(
                "SELECT id, title, due FROM reminders WHERE state='scheduled' ORDER BY due LIMIT 20")]

    @server.tool
    def get_preferences() -> dict[str, str]:
        """Read the preferences the user explicitly saved in Hey GIG."""
        return memory.snapshot()

    @server.tool
    def search_workspace(query: str) -> dict:
        """Read relevant conversation, research, scans, reminders, routines and recent task status."""
        if not 1 <= len(query.strip()) <= 500:
            raise ValueError('Enter a question up to 500 characters.')
        return workspace_context(library, memory, query)

    if propose_upload is not None:
        @server.tool
        def draft_drive_upload(document_id: int) -> dict:
            """Propose the specified scan for upload and return its approval details."""
            if not 1 <= document_id < 2**63:
                raise ValueError('Choose a valid scan ID.')
            return propose_upload(document_id)

    return server


def main():
    from gig.library import Library
    from gig.server import library_path

    build_mcp(Library(library_path())).run(transport='stdio')


if __name__ == '__main__':
    main()
