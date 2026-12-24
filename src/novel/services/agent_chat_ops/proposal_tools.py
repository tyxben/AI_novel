"""Phase 4 three-stage propose / accept / regenerate tools mixin."""

from __future__ import annotations

from typing import Any


class ProposalToolsMixin:
    """Mixin providing propose_*, accept_proposal, and regenerate_section tools."""

    workspace: str
    _project_path: str

    def _get_tool_facade(self):
        """Create a ``NovelToolFacade`` bound to this executor's workspace.

        Imported lazily so tests can patch the symbol in this module's
        namespace before facade module is loaded.
        """
        from src.novel.services.tool_facade import NovelToolFacade

        return NovelToolFacade(workspace=self.workspace)

    def _envelope_to_dict(self, envelope: Any) -> dict:
        """Normalize a ProposalEnvelope-like object to a dict for the LLM."""
        if isinstance(envelope, dict):
            return envelope
        to_dict = getattr(envelope, "to_dict", None)
        if callable(to_dict):
            result = to_dict()
            if isinstance(result, dict):
                return result
        # Last-resort fallback — never raise
        return {"error": "invalid envelope", "raw": str(envelope)[:500]}

    def _tool_propose_project_setup(
        self, inspiration: str, hints: dict | None = None
    ) -> dict:
        facade = self._get_tool_facade()
        envelope = facade.propose_project_setup(
            inspiration=inspiration, hints=hints
        )
        return self._envelope_to_dict(envelope)

    def _tool_propose_synopsis(self) -> dict:
        facade = self._get_tool_facade()
        envelope = facade.propose_synopsis(project_path=self._project_path)
        return self._envelope_to_dict(envelope)

    def _tool_propose_main_outline(
        self, custom_ideas: str | None = None
    ) -> dict:
        facade = self._get_tool_facade()
        envelope = facade.propose_main_outline(
            project_path=self._project_path, custom_ideas=custom_ideas
        )
        return self._envelope_to_dict(envelope)

    def _tool_propose_characters(self, synopsis: str | None = None) -> dict:
        facade = self._get_tool_facade()
        envelope = facade.propose_characters(
            project_path=self._project_path, synopsis=synopsis
        )
        return self._envelope_to_dict(envelope)

    def _tool_propose_world_setting(
        self, synopsis: str | None = None
    ) -> dict:
        facade = self._get_tool_facade()
        envelope = facade.propose_world_setting(
            project_path=self._project_path, synopsis=synopsis
        )
        return self._envelope_to_dict(envelope)

    def _tool_propose_story_arcs(self) -> dict:
        facade = self._get_tool_facade()
        envelope = facade.propose_story_arcs(project_path=self._project_path)
        return self._envelope_to_dict(envelope)

    def _tool_propose_volume_breakdown(
        self, synopsis: str | None = None
    ) -> dict:
        facade = self._get_tool_facade()
        envelope = facade.propose_volume_breakdown(
            project_path=self._project_path, synopsis=synopsis
        )
        return self._envelope_to_dict(envelope)

    def _tool_propose_volume_outline(self, volume_number: int) -> dict:
        facade = self._get_tool_facade()
        envelope = facade.propose_volume_outline(
            project_path=self._project_path, volume_number=int(volume_number)
        )
        return self._envelope_to_dict(envelope)

    def _tool_propose_chapter_brief(self, chapter_number: int) -> dict:
        facade = self._get_tool_facade()
        envelope = facade.propose_chapter_brief(
            project_path=self._project_path, chapter_number=int(chapter_number)
        )
        return self._envelope_to_dict(envelope)

    def _tool_accept_proposal(
        self,
        proposal_id: str,
        proposal_type: str,
        data: dict,
    ) -> dict:
        if not proposal_id or not isinstance(proposal_id, str):
            return {"error": "proposal_id 必填"}
        if not proposal_type or not isinstance(proposal_type, str):
            return {"error": "proposal_type 必填"}
        if not isinstance(data, dict):
            return {"error": "data 必须是 dict"}

        facade = self._get_tool_facade()
        result = facade.accept_proposal(
            project_path=self._project_path,
            proposal_id=proposal_id,
            proposal_type=proposal_type,
            data=data,
        )
        return self._envelope_to_dict(result)

    def _tool_regenerate_section(
        self,
        section: str,
        hints: str = "",
        volume_number: int | None = None,
    ) -> dict:
        if not section or not isinstance(section, str):
            return {"error": "section 必填"}
        facade = self._get_tool_facade()
        envelope = facade.regenerate_section(
            project_path=self._project_path,
            section=section,
            hints=hints or "",
            volume_number=(
                int(volume_number) if volume_number is not None else None
            ),
        )
        return self._envelope_to_dict(envelope)
