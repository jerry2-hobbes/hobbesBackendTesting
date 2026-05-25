"""Model metadata coverage for organization-delete cascades."""

from db.models.api_key import ApiKey
from db.models.ask_hobbes_chat import AskHobbesChat
from db.models.ask_hobbes_history import AskHobbesHistory
from db.models.company_profile import CompanyProfile
from db.models.eval_dataset import (
    BaselineScoreAggregate,
    BaselineTraceScore,
    CustomEvalScoreAggregate,
    CustomEvalScoringRun,
    CustomEvalScoringSchedule,
    CustomEvalSet,
    CustomEvalTraceScore,
    EvalDataset,
    EvalDatasetItem,
    EvalRun,
    EvalRunItem,
    EvalSimulationBatch,
)
from db.models.knowledge_gap import (
    KnowledgeGapAnalysisRun,
    KnowledgeGapAnalysisSchedule,
    KnowledgeGapRawFinding,
    KnowledgeGapSummary,
    OptimizationPipelineSchedule,
)
from db.models.knowledge_source import KnowledgeSource
from db.models.organization_invitation import OrganizationInvitation
from db.models.organization_member import OrganizationMember
from db.models.organization_scraped_url import OrganizationScrapedUrl
from db.models.organization_scraping_metadata import OrganizationScrapingMetadata
from db.models.processed_page import ProcessedPage
from db.models.session_insights import SessionInsights
from db.models.session_recording import SessionRecording
from db.models.session_token_usage import SessionTokenUsage
from db.models.session_transcript_entry import SessionTranscriptEntry
from db.models.walkthrough import Walkthrough


def _ondelete(column) -> str | None:
    foreign_keys = list(column.foreign_keys)
    assert len(foreign_keys) == 1
    return foreign_keys[0].ondelete


def test_direct_organization_fks_cascade():
    columns = [
        ApiKey.organization_id,
        AskHobbesChat.organization_id,
        AskHobbesHistory.organization_id,
        BaselineScoreAggregate.organization_id,
        BaselineTraceScore.organization_id,
        CompanyProfile.organization_id,
        CustomEvalScoreAggregate.organization_id,
        CustomEvalScoringRun.organization_id,
        CustomEvalScoringSchedule.organization_id,
        CustomEvalSet.organization_id,
        CustomEvalTraceScore.organization_id,
        EvalDataset.organization_id,
        EvalRun.organization_id,
        EvalSimulationBatch.organization_id,
        KnowledgeGapAnalysisRun.organization_id,
        KnowledgeGapAnalysisSchedule.organization_id,
        KnowledgeGapRawFinding.organization_id,
        KnowledgeGapSummary.organization_id,
        KnowledgeSource.organization_id,
        OptimizationPipelineSchedule.organization_id,
        OrganizationInvitation.organization_id,
        OrganizationMember.organization_id,
        OrganizationScrapingMetadata.organization_id,
        SessionRecording.organization_id,
        Walkthrough.organization_id,
    ]

    assert all(_ondelete(column) == "CASCADE" for column in columns)


def test_indirect_child_fks_match_delete_semantics():
    cascade_columns = [
        EvalDatasetItem.dataset_id,
        EvalRun.dataset_id,
        EvalRunItem.run_id,
        KnowledgeGapRawFinding.run_id,
        OrganizationScrapedUrl.scraping_metadata_id,
        ProcessedPage.knowledge_source_id,
        SessionInsights.session_recording_id,
        SessionTokenUsage.session_recording_id,
        SessionTranscriptEntry.session_recording_id,
        AskHobbesHistory.chat_id,
    ]
    set_null_columns = [
        CustomEvalScoringRun.schedule_id,
        KnowledgeGapAnalysisRun.schedule_id,
        KnowledgeGapSummary.run_id,
    ]

    assert all(_ondelete(column) == "CASCADE" for column in cascade_columns)
    assert all(_ondelete(column) == "SET NULL" for column in set_null_columns)
