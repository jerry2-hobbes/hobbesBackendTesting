"""
Database seeding script for local development.
Creates essential test data for all main tables.
"""

import asyncio
import os
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4
from dotenv import load_dotenv
from pathlib import Path
from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession
from sqlalchemy.orm import sessionmaker
from sqlalchemy import select, text

# Import all models
from db.models import Base
from db.models.organization import Organization
from db.models.user import User
from db.models.organization_member import OrganizationMember
from db.models.company_profile import CompanyProfile
from db.models.company_key_feature import CompanyKeyFeature
from db.models.walkthrough import Walkthrough
from db.models.session_recording import SessionRecording
from db.models.session_transcript_entry import SessionTranscriptEntry
from db.models.session_sales_summary import SessionSalesSummary
from db.models.session_conversation_timeline import SessionConversationTimeline
from db.models.session_topics import SessionTopics
from db.models.session_objections import SessionObjections
from db.models.session_tool_call import SessionToolCall
from db.models.session_diagnostics import SessionDiagnostics
from db.models.hyperspell_credential import HyperspellCredential
from db.models.knowledge_source import KnowledgeSource
from db.models.knowledge_gap import KnowledgeGapAnalysisRun, KnowledgeGapRawFinding, KnowledgeGapSummary
from db.models.organization_documentation_source import OrganizationDocumentationSource
from db.models.organization_knowledge_asset import OrganizationKnowledgeAsset
from db.models.organization_video import OrganizationVideo
from db.models.presentation import PresentationDeck, PresentationSlide
from db.models.processed_page import ProcessedPage
from db.models.people_profile import PeopleProfile
from db.models.account import Account
from db.models.prompt_version_metadata import PromptVersionMetadata
from db.models.sales_agent import SalesAgent
from db.models.sales_agent_prompt_config import SalesAgentPromptConfig
from db.models.sales_agent_voice_revision import SalesAgentVoiceRevision
from db.models.slack_integration import SlackIntegration
from db.models.video_segment import VideoSegment
from db.models.video_segmentation import VideoSegmentation
from db.repositories.account_repository import AccountRepository
from demo.config import DEMO_ORGANIZATION_ID, demo_asset_url


DEMO_USER_ID = UUID("00000000-0000-0000-0000-000000000001")
HOBBES_TEST_ORGANIZATION_ID = UUID("b599ad81-6d0a-4abd-b1bb-eb41559a309f")
DEMO_PROMPT_NAME = "sales_agent_full_hobbes_default_organization_org_e8520687_c73b_4331_a6c1_e2fc534cdc20"

# Load environment variables (project root .env or backend/.env)
try:
    here = Path(__file__).resolve()
    candidate_paths = [
        here.parents[2] / ".env",  # project root
        here.parents[1] / ".env",  # backend/.env
    ]
    loaded = False
    for p in candidate_paths:
        if p.exists():
            load_dotenv(dotenv_path=str(p))
            loaded = True
            break
    if not loaded:
        load_dotenv()  # fallback to default search
except Exception:
    load_dotenv()

class DatabaseSeeder:
    def __init__(self):
        self.engine = None
        self.session_factory = None
        self.test_data = {}

    def _get_connection_string(self) -> str:
        """Get database connection string from environment variables."""
        # Try Supabase connection first
        db_host = os.getenv("SUPABASE_DB_HOST")
        db_port = os.getenv("SUPABASE_DB_PORT", "5432")
        db_name = os.getenv("SUPABASE_DB_NAME")
        db_user = os.getenv("SUPABASE_DB_USER")
        db_password = os.getenv("SUPABASE_DB_PASSWORD")

        if all([db_host, db_name, db_user, db_password]):
            return f"postgresql+asyncpg://{db_user}:{db_password}@{db_host}:{db_port}/{db_name}"

        # Fallback to DATABASE_URL
        database_url = os.getenv("DATABASE_URL")
        if database_url:
            # Convert postgresql:// to postgresql+asyncpg://
            if database_url.startswith("postgresql://"):
                database_url = database_url.replace("postgresql://", "postgresql+asyncpg://")
            return database_url

        # Default local connection
        return "postgresql+asyncpg://postgres:postgres@localhost:5432/hobbes_dev"

    async def connect(self):
        """Connect to database."""
        connection_string = self._get_connection_string()
        print("📡 Connecting to database...")

        self.engine = create_async_engine(
            connection_string,
            echo=False,
            pool_pre_ping=True,
            connect_args={
                "statement_cache_size": 0,
                "prepared_statement_cache_size": 0,
                "prepared_statement_name_func": lambda: f"__asyncpg_{uuid4()}__",
            },
        )

        self.session_factory = sessionmaker(
            self.engine,
            class_=AsyncSession,
            expire_on_commit=False
        )

        # Test connection
        async with self.engine.begin() as conn:
            await conn.execute(text("SELECT 1"))
        print("✅ Database connected successfully")

    async def create_tables(self):
        """Create all tables if they don't exist."""
        print("🔨 Creating/verifying database tables...")
        async with self.engine.begin() as conn:
            await conn.execute(text("CREATE EXTENSION IF NOT EXISTS pgcrypto"))
            await conn.execute(text("""
                DO $$
                BEGIN
                    IF NOT EXISTS (
                        SELECT 1 FROM pg_type
                        WHERE typname = 'knowledge_gap_resolution_type'
                    ) THEN
                        CREATE TYPE knowledge_gap_resolution_type AS ENUM (
                            'prompt_update',
                            'other'
                        );
                    END IF;
                END $$;
            """))
            await conn.run_sync(Base.metadata.create_all)
        print("✅ Tables ready")

    async def clear_existing_data(self, session: AsyncSession):
        """Clear existing test data (optional - comment out if you want to preserve data)."""
        print("🧹 Clearing existing data...")

        # Delete in correct order due to foreign key constraints
        tables_to_clear = [
            SessionTranscriptEntry,
            SessionToolCall,
            SessionObjections,
            SessionTopics,
            SessionConversationTimeline,
            SessionSalesSummary,
            SessionDiagnostics,
            SessionRecording,
            PeopleProfile,
            Account,
            KnowledgeGapRawFinding,
            KnowledgeGapSummary,
            KnowledgeGapAnalysisRun,
            PromptVersionMetadata,
            SalesAgentVoiceRevision,
            SalesAgentPromptConfig,
            SalesAgent,
            SlackIntegration,
            OrganizationKnowledgeAsset,
            OrganizationVideo,
            OrganizationDocumentationSource,
            ProcessedPage,
            KnowledgeSource,
            Walkthrough,
            CompanyKeyFeature,
            CompanyProfile,
            HyperspellCredential,
            OrganizationMember,
            Organization,
            User
        ]

        for model in tables_to_clear:
            result = await session.execute(select(model))
            entities = result.scalars().all()
            for entity in entities:
                await session.delete(entity)

        await session.commit()
        print("✅ Existing data cleared")

    async def seed_users(self, session: AsyncSession):
        """Create test users."""
        print("👤 Creating users...")

        users_data = [
            {
                "firebase_uid": "test_uid_admin",
                "email": "admin@hobbes.test",
                "display_name": "Admin User",
                "timezone": "America/New_York"
            },
            {
                "firebase_uid": "test_uid_user1",
                "email": "user1@hobbes.test",
                "display_name": "Test User 1",
                "timezone": "America/Los_Angeles"
            },
            {
                "firebase_uid": "test_uid_user2",
                "email": "user2@hobbes.test",
                "display_name": "Test User 2",
                "timezone": "Europe/London"
            },
            {
                "id": DEMO_USER_ID,
                "firebase_uid": "demo_hobbes_daytona",
                "email": "demo@hihobbes.com",
                "display_name": "Ramp Demo Admin",
                "timezone": "America/Los_Angeles"
            }
        ]

        created_count = 0
        for user_data in users_data:
            # Check if user already exists
            result = await session.execute(
                select(User).where(User.email == user_data["email"])
            )
            existing_user = result.scalar_one_or_none()

            if existing_user:
                print(f"   ⚠️  User {user_data['email']} already exists, skipping")
                self.test_data.setdefault('users', []).append(existing_user)
            else:
                user = User(**user_data)
                session.add(user)
                self.test_data.setdefault('users', []).append(user)
                created_count += 1

        await session.commit()
        print(f"✅ Created {created_count} new users (total: {len(self.test_data['users'])})")

    async def seed_organizations(self, session: AsyncSession):
        """Create test organizations."""
        print("🏢 Creating organizations...")

        orgs_data = [
            {
                "name": "Acme Corporation",
                "company_url": "https://acme.example.com",
                "support_email": "support@acme.example.com",
                "created_by_user_id": self.test_data['users'][0].id,
                "legacy_firestore_id": "org_acme_legacy",
                "platform_resources": {
                    "slack": "acme.slack.com",
                    "docs": "docs.acme.com"
                }
            },
            {
                "name": "TechStart Inc",
                "company_url": "https://techstart.example.com",
                "support_email": "help@techstart.example.com",
                "created_by_user_id": self.test_data['users'][1].id,
                "legacy_firestore_id": "org_techstart_legacy"
            },
            {
                "name": "Demo Company",
                "company_url": "https://demo.example.com",
                "support_email": "demo@example.com",
                "created_by_user_id": self.test_data['users'][0].id,
                "legacy_firestore_id": "org_demo_legacy"
            },
            {
                "id": DEMO_ORGANIZATION_ID,  # Use this as the actual UUID
                "name": "Ramp",
                "company_url": "https://ramp.example.com",
                "support_email": "sales@ramp.example.com",
                "created_by_user_id": self.test_data['users'][0].id,
                "platform_resources": {
                    "slack": "ramp.slack.com",
                    "docs": "docs.ramp.example.com",
                    "help": "support.ramp.example.com"
                }
            },
            {
                "id": HOBBES_TEST_ORGANIZATION_ID,  # Another test organization
                "name": "Hobbes Test Organization",
                "company_url": "https://test.hobbes.example.com",
                "support_email": "test@hobbes.example.com",
                "created_by_user_id": self.test_data['users'][0].id,
                "platform_resources": {
                    "slack": "test.hobbes.slack.com",
                    "docs": "test.docs.hobbes.com"
                }
            }
        ]

        created_count = 0
        for org_data in orgs_data:
            # Check if organization already exists by ID or legacy_firestore_id
            if 'id' in org_data:
                # Check by explicit ID first
                result = await session.execute(
                    select(Organization).where(Organization.id == org_data["id"])
                )
                existing_org = result.scalar_one_or_none()
            else:
                existing_org = None

            if not existing_org and 'legacy_firestore_id' in org_data:
                # Check by legacy_firestore_id
                result = await session.execute(
                    select(Organization).where(Organization.legacy_firestore_id == org_data["legacy_firestore_id"])
                )
                existing_org = result.scalar_one_or_none()

            if existing_org:
                print(f"   ⚠️  Organization {org_data['name']} already exists, skipping")
                if org_data.get("id") == DEMO_ORGANIZATION_ID:
                    for key, value in org_data.items():
                        setattr(existing_org, key, value)
                self.test_data.setdefault('organizations', []).append(existing_org)
            else:
                org = Organization(**org_data)
                session.add(org)
                self.test_data.setdefault('organizations', []).append(org)
                created_count += 1

        await session.commit()
        print(f"✅ Created {created_count} new organizations (total: {len(self.test_data['organizations'])})")

    async def seed_organization_members(self, session: AsyncSession):
        """Create organization memberships."""
        print("👥 Creating organization memberships...")

        # Admin user is member of all orgs
        memberships = [
            {"user_id": self.test_data['users'][0].id, "organization_id": self.test_data['organizations'][0].id, "role": "admin"},
            {"user_id": self.test_data['users'][0].id, "organization_id": self.test_data['organizations'][1].id, "role": "admin"},
            {"user_id": self.test_data['users'][0].id, "organization_id": self.test_data['organizations'][2].id, "role": "admin"},
            {"user_id": self.test_data['users'][3].id, "organization_id": self.test_data['organizations'][3].id, "role": "admin"},
            # User 1 is member of first two orgs
            {"user_id": self.test_data['users'][1].id, "organization_id": self.test_data['organizations'][0].id, "role": "member"},
            {"user_id": self.test_data['users'][1].id, "organization_id": self.test_data['organizations'][1].id, "role": "admin"},
            # User 2 is member of first org only
            {"user_id": self.test_data['users'][2].id, "organization_id": self.test_data['organizations'][0].id, "role": "member"},
        ]

        created_count = 0
        for membership_data in memberships:
            # Check if membership already exists
            result = await session.execute(
                select(OrganizationMember).where(
                    (OrganizationMember.user_id == membership_data["user_id"]) &
                    (OrganizationMember.organization_id == membership_data["organization_id"])
                ).limit(1)
            )
            existing = result.scalar_one_or_none()

            if not existing:
                membership = OrganizationMember(**membership_data)
                session.add(membership)
                created_count += 1
            else:
                print(f"   ⚠️  Membership already exists for user {membership_data['user_id']} in org {membership_data['organization_id']}")

        await session.commit()
        print(f"✅ Created {created_count} new organization memberships")

    async def seed_company_profiles(self, session: AsyncSession):
        """Create company profiles."""
        print("🏭 Creating company profiles...")

        profiles_data = [
            {
                "organization_id": self.test_data['organizations'][0].id,
                "company_name": "Acme Corporation",
                "product": "Acme CRM, Acme Analytics, Acme Workflow",
                "summary": "Leading provider of enterprise software solutions for businesses looking for scalable, reliable tools with 99.99% uptime and 24/7 support.",
                "tone_guide": "Professional, knowledgeable, helpful. Focus on enterprise-grade reliability and customer success.",
                "help_center_url": "https://help.acme.com"
            },
            {
                "organization_id": self.test_data['organizations'][1].id,
                "company_name": "TechStart Inc",
                "product": "TechStart Assistant, TechStart Analytics",
                "summary": "AI-powered productivity tools for modern teams. Easy integration with existing workflows and affordable pricing for SMBs.",
                "tone_guide": "Friendly, innovative, approachable. Emphasize ease of use and AI capabilities.",
                "help_center_url": "https://docs.techstart.com"
            },
            {
                "organization_id": self.test_data['organizations'][3].id,
                "company_name": "Ramp",
                "product": "Corporate cards, expense management, bill pay, procurement, accounting automation, and spend controls for modern finance teams",
                "summary": "Finance operations platform for startups and mid-market teams that want tighter spend controls, faster month-end close, automated expense workflows, and cleaner accounting integrations.",
                "tone_guide": "Consultative, crisp, and finance-operator friendly. Ask about company stage, finance stack, spend volume, approval workflows, and accounting system before recommending a path.",
                "help_center_url": "https://docs.ramp.example.com"
            }
        ]

        for profile_data in profiles_data:
            # Check if profile already exists
            result = await session.execute(
                select(CompanyProfile).where(CompanyProfile.organization_id == profile_data["organization_id"])
            )
            existing_profile = result.scalar_one_or_none()

            if existing_profile:
                print(f"   ⚠️  Company profile for {profile_data['company_name']} already exists, updating")
                for key, value in profile_data.items():
                    setattr(existing_profile, key, value)
                self.test_data.setdefault('company_profiles', []).append(existing_profile)
                profile = existing_profile
            else:
                profile = CompanyProfile(**profile_data)
                session.add(profile)
                await session.flush()  # Flush to get the ID
                self.test_data.setdefault('company_profiles', []).append(profile)

            if profile_data["company_name"] in {"Acme Corporation", "Ramp"}:
                existing_features_result = await session.execute(
                    select(CompanyKeyFeature).where(CompanyKeyFeature.company_profile_id == profile.id)
                )
                for existing_feature in existing_features_result.scalars().all():
                    await session.delete(existing_feature)

            # Add key features.
            if profile_data["company_name"] == "Acme Corporation":
                features = [
                    {"company_profile_id": profile.id, "feature_text": "Enterprise SSO - Single sign-on for enterprise security", "display_order": 1},
                    {"company_profile_id": profile.id, "feature_text": "Advanced Analytics - Real-time insights and reporting", "display_order": 2},
                    {"company_profile_id": profile.id, "feature_text": "API Access - Full REST API for integrations", "display_order": 3}
                ]
                for feature_data in features:
                    feature = CompanyKeyFeature(**feature_data)
                    session.add(feature)
            elif profile_data["company_name"] == "Ramp":
                features = [
                    {"company_profile_id": profile.id, "feature_text": "Spend controls - Policy-based limits, approvals, and merchant controls for distributed teams", "display_order": 1},
                    {"company_profile_id": profile.id, "feature_text": "Accounting automation - Sync transactions, receipts, and reimbursements into the finance stack", "display_order": 2},
                    {"company_profile_id": profile.id, "feature_text": "Procurement and bill pay - Centralize vendor spend, invoices, approvals, and payment workflows", "display_order": 3}
                ]
                for feature_data in features:
                    feature = CompanyKeyFeature(**feature_data)
                    session.add(feature)

        await session.commit()
        print(f"✅ Created {len(profiles_data)} company profiles with features")

    async def seed_walkthroughs(self, session: AsyncSession):
        """Create test walkthroughs."""
        print("🎬 Creating walkthroughs...")

        walkthroughs_data = [
            {
                "legacy_firestore_id": "wt_acme_onboarding",
                "organization_id": self.test_data['organizations'][0].id,
                "created_by_user_id": self.test_data['users'][0].id,
                "title": "Acme CRM Onboarding",
                "description": "Complete onboarding walkthrough for new Acme CRM users",
                "context": "This walkthrough covers: 1. Account setup, 2. Dashboard overview, 3. Creating first project",
                "status": "completed",
                "video_url": "https://storage.example.com/walkthroughs/acme_onboarding.mp4"
            },
            {
                "legacy_firestore_id": "wt_acme_advanced",
                "organization_id": self.test_data['organizations'][0].id,
                "created_by_user_id": self.test_data['users'][0].id,
                "title": "Advanced Features Tutorial",
                "description": "Learn about advanced features in Acme Analytics",
                "context": "Advanced reporting, custom dashboards, API integration",
                "status": "completed",
                "video_url": "https://storage.example.com/walkthroughs/acme_advanced.mp4"
            },
            {
                "legacy_firestore_id": "wt_techstart_demo",
                "organization_id": self.test_data['organizations'][1].id,
                "created_by_user_id": self.test_data['users'][1].id,
                "title": "TechStart Product Demo",
                "description": "Quick demo of TechStart Assistant features",
                "status": "processing"
            },
            {
                "legacy_firestore_id": "wt_hobbes_demo_workspace",
                "organization_id": self.test_data['organizations'][3].id,
                "created_by_user_id": self.test_data['users'][3].id,
                "title": "Ramp Demo Workspace Tour",
                "description": "A short walkthrough covering Ramp buyer chat, session review, people, and knowledge gap workflows",
                "context": "Show how a startup finance prospect asks spend-control, procurement, accounting, and security questions; how the session is captured; and how repeated unanswered questions become actionable knowledge gaps.",
                "status": "completed",
                "file_name": "hobbes-demo-workspace-tour.md",
                "video_url": demo_asset_url("product/hobbes-demo-workspace-tour.md"),
                "video_storage_path": "knowledge_assets/e8520687-c73b-4331-a6c1-e2fc534cdc20/videos/hobbes-demo-workspace-tour.md"
            }
        ]

        created_count = 0
        for walkthrough_data in walkthroughs_data:
            # Check if walkthrough already exists
            result = await session.execute(
                select(Walkthrough).where(Walkthrough.legacy_firestore_id == walkthrough_data["legacy_firestore_id"])
            )
            existing_walkthrough = result.scalar_one_or_none()

            if existing_walkthrough:
                print(f"   ⚠️  Walkthrough {walkthrough_data['title']} already exists, skipping")
                self.test_data.setdefault('walkthroughs', []).append(existing_walkthrough)
            else:
                walkthrough = Walkthrough(**walkthrough_data)
                session.add(walkthrough)
                self.test_data.setdefault('walkthroughs', []).append(walkthrough)
                created_count += 1

        await session.commit()
        print(f"✅ Created {created_count} walkthroughs")

    async def seed_demo_assets_and_mocks(self, session: AsyncSession):
        """Create a realistic, self-contained Hobbes demo tenant surface."""
        print("🧩 Creating demo assets, agent versions, and mock integrations...")

        demo_org = self.test_data['organizations'][3]
        demo_user = self.test_data['users'][3]
        now = datetime.now(timezone.utc)
        demo_assets_root = Path(__file__).resolve().parents[1] / "demo_assets"
        demo_video_path = demo_assets_root / "videos" / "hobbes-demo-workspace-tour.mp4"
        demo_video_size = demo_video_path.stat().st_size if demo_video_path.exists() else 9_384_009

        doc_source_result = await session.execute(
            select(OrganizationDocumentationSource).where(
                (OrganizationDocumentationSource.organization_id == demo_org.id) &
                (OrganizationDocumentationSource.base_url == "https://docs.ramp.example.com")
            )
        )
        doc_source = doc_source_result.scalar_one_or_none()
        if not doc_source:
            doc_source = OrganizationDocumentationSource(
                organization_id=demo_org.id,
                base_url="https://docs.ramp.example.com",
                source_name="Ramp Demo Docs",
                last_crawled_at=now - timedelta(hours=2),
                crawl_status="completed",
                total_pages_crawled=4,
                is_active=True,
            )
            session.add(doc_source)
            await session.flush()

        knowledge_source_result = await session.execute(
            select(KnowledgeSource).where(
                KnowledgeSource.legacy_firestore_id == "ks_hobbes_demo_docs"
            )
        )
        knowledge_source = knowledge_source_result.scalar_one_or_none()
        if not knowledge_source:
            knowledge_source = KnowledgeSource(
                legacy_firestore_id="ks_hobbes_demo_docs",
                organization_id=demo_org.id,
                created_by_user_id=demo_user.id,
                name="Ramp Demo Knowledge Base",
                source_url="https://docs.ramp.example.com",
                type="website",
                status="ready",
                ui_status="synced",
                crawler_service="seed_demo",
                crawler_session_id="seed-demo-docs",
                weight=2.0,
            )
            session.add(knowledge_source)
            await session.flush()

        page_data = [
            (
                "pricing-packaging",
                "https://docs.ramp.example.com/pricing-packaging",
                "Ramp Pricing and Packaging",
                "Package guidance for corporate cards, expense management, bill pay, procurement controls, accounting automation, and implementation scope.",
            ),
            (
                "crm-migration",
                "https://docs.ramp.example.com/integrations/accounting",
                "Accounting Integration Checklist",
                "QuickBooks, NetSuite, and Sage Intacct integration guidance, category mapping, reimbursement sync, and ERP cutover planning.",
            ),
            (
                "security-retention",
                "https://docs.ramp.example.com/security/retention",
                "Security and Financial Data Controls",
                "SOC 2 posture, role-based access, finance data handling, retention controls, audit logs, and procurement handoff.",
            ),
        ]
        created_pages = 0
        for page_id, url, title, content in page_data:
            existing_page_result = await session.execute(
                select(ProcessedPage).where(
                    (ProcessedPage.knowledge_source_id == knowledge_source.id) &
                    (ProcessedPage.crawler_page_id == page_id)
                )
            )
            if existing_page_result.scalar_one_or_none():
                continue
            session.add(ProcessedPage(
                knowledge_source_id=knowledge_source.id,
                crawler_page_id=page_id,
                original_url=url,
                title=title,
                cleaned_html_content=f"<article><h1>{title}</h1><p>{content}</p></article>",
                ai_content=content,
                crawler_type="seed_demo",
                parent_crawler_session_id="seed-demo-docs",
                language="en",
                site_name="Ramp Demo Docs",
            ))
            created_pages += 1

        knowledge_assets = [
            {
                "asset_type": "markdown",
                "title": "Ramp Security and Compliance Packet",
                "filename": "soc2-security-packet.md",
                "storage_path": f"knowledge_assets/{demo_org.id}/security/soc2-security-packet.md",
                "url": demo_asset_url("security/soc2-security-packet.md"),
                "file_size_bytes": 9800,
                "summary": "Enterprise security packet covering SOC 2 alignment, financial data handling, role-based access, retention, deletion, and procurement routing.",
                "extracted_content": {
                    "sections": [
                        {"title": "Financial Data Handling", "text": "Card, invoice, reimbursement, and accounting data are scoped to each customer organization with role-based access controls."},
                        {"title": "Procurement Notes", "text": "Route DPA, SOC 2, and security packet requests to the account team with buyer timeline and finance system context."},
                    ],
                    "source_url": demo_asset_url("security/soc2-security-packet.md"),
                },
                "facets": {
                    "topics": ["SOC 2", "financial data", "role-based access", "DPA"],
                    "buyer_stage": "security_review",
                    "recommended_action": "send_security_packet",
                },
            },
            {
                "asset_type": "markdown",
                "title": "Spend Data Retention FAQ",
                "filename": "data-retention-faq.md",
                "storage_path": f"knowledge_assets/{demo_org.id}/security/data-retention-faq.md",
                "url": demo_asset_url("security/data-retention-faq.md"),
                "file_size_bytes": 6100,
                "summary": "Approved retention language for finance records, receipts, reimbursements, vendor records, audit logs, and enterprise configuration.",
                "extracted_content": {
                    "sections": [
                        {"title": "Default Retention", "text": "Finance records are retained for the active customer lifecycle unless configured otherwise by contract and policy."},
                        {"title": "Enterprise Controls", "text": "Enterprise customers can configure retention windows by data type and export audit logs for review."},
                    ],
                    "source_url": demo_asset_url("security/data-retention-faq.md"),
                },
                "facets": {
                    "topics": ["retention", "receipts", "audit logs", "enterprise controls"],
                    "buyer_stage": "security_review",
                },
            },
            {
                "asset_type": "markdown",
                "title": "Ramp Pricing and Packaging One-Pager",
                "filename": "pricing-packaging-one-pager.md",
                "storage_path": f"knowledge_assets/{demo_org.id}/sales/pricing-packaging-one-pager.md",
                "url": demo_asset_url("sales/pricing-packaging-one-pager.md"),
                "file_size_bytes": 7200,
                "summary": "Buyer-safe packaging guidance for corporate cards, expense automation, procurement, bill pay, accounting integrations, and implementation support.",
                "extracted_content": {
                    "sections": [
                        {"title": "Packaging Guidance", "text": "Package by company size, monthly spend volume, entities, accounting stack, procurement complexity, and implementation scope."},
                        {"title": "Recommended Follow-Up", "text": "Offer a pricing walkthrough and finance workflow scoping call for high-intent buyers."},
                    ],
                    "source_url": demo_asset_url("sales/pricing-packaging-one-pager.md"),
                },
                "facets": {
                    "topics": ["pricing", "packaging", "corporate cards", "procurement", "bill pay"],
                    "buyer_stage": "commercial_evaluation",
                    "recommended_action": "book_pricing_walkthrough",
                },
            },
            {
                "asset_type": "markdown",
                "title": "Accounting Integration Checklist",
                "filename": "crm-migration-checklist.md",
                "storage_path": f"knowledge_assets/{demo_org.id}/product/crm-migration-checklist.md",
                "url": demo_asset_url("product/crm-migration-checklist.md"),
                "file_size_bytes": 8400,
                "summary": "Implementation checklist for QuickBooks, NetSuite, and Sage Intacct integrations, category mapping, reimbursement sync, and ERP cutover planning.",
                "extracted_content": {
                    "sections": [
                        {"title": "Supported Transition Plan", "text": "Preserve structured spend, receipt, reimbursement, and vendor data while the finance stack transition is in progress."},
                        {"title": "Checklist", "text": "Confirm system of record, map GL categories, plan reimbursement sync, and set ERP export guardrails."},
                    ],
                    "source_url": demo_asset_url("product/crm-migration-checklist.md"),
                },
                "facets": {
                    "topics": ["QuickBooks", "NetSuite", "Sage Intacct", "ERP migration", "GL mapping"],
                    "buyer_stage": "technical_validation",
                    "recommended_action": "schedule_implementation_review",
                },
            },
            {
                "asset_type": "video",
                "title": "Ramp Finance Workflow Tour",
                "filename": "hobbes-demo-workspace-tour.mp4",
                "storage_path": f"knowledge_assets/{demo_org.id}/videos/hobbes-demo-workspace-tour.mp4",
                "url": demo_asset_url("videos/hobbes-demo-workspace-tour.mp4"),
                "file_size_bytes": demo_video_size,
                "summary": "Seeded product tour recording covering a synthetic Ramp workspace with startup finance buyers, spend-control sessions, accounting questions, knowledge gaps, assets, and agent configuration.",
                "extracted_content": {
                    "chapters": [
                        {"title": "Ramp dashboard overview", "start_seconds": 0, "summary": "Review session volume and high-intent finance buyer signals."},
                        {"title": "Spend workflow sessions", "start_seconds": 6, "summary": "Inspect transcripts, objections, and follow-up context for card controls, procurement, and accounting sync."},
                        {"title": "Finance buyer qualification", "start_seconds": 12, "summary": "Review buyer profiles, account context, and intent."},
                        {"title": "Knowledge and assets", "start_seconds": 18, "summary": "Connect recurring Ramp buyer gaps to approved content and agent guidance."},
                    ],
                    "source_url": demo_asset_url("videos/hobbes-demo-workspace-tour.mp4"),
                },
                "facets": {
                    "topics": ["dashboard", "sessions", "people", "knowledge gaps"],
                    "content_type": "product_tour",
                    "thumbnail_url": demo_asset_url("thumbnails/hobbes-session-thumb.svg"),
                },
            },
        ]

        created_assets = 0
        for asset_data in knowledge_assets:
            asset_lookup = (
                (OrganizationKnowledgeAsset.organization_id == demo_org.id) &
                (OrganizationKnowledgeAsset.storage_path == asset_data["storage_path"])
            )
            existing_asset_result = await session.execute(
                select(OrganizationKnowledgeAsset).where(asset_lookup)
            )
            asset = existing_asset_result.scalar_one_or_none()
            if not asset:
                asset = OrganizationKnowledgeAsset(
                    organization_id=demo_org.id,
                    documentation_source_id=doc_source.id if asset_data["asset_type"] != "video" else None,
                    created_by_user_id=demo_user.id,
                    processing_status="completed",
                    processed_at=now - timedelta(hours=1),
                    **asset_data,
                )
                session.add(asset)
                created_assets += 1
            else:
                for key, value in asset_data.items():
                    setattr(asset, key, value)
                asset.documentation_source_id = doc_source.id if asset.asset_type != "video" else None
                asset.processing_status = "completed"
                asset.processing_error = None
                asset.processed_at = asset.processed_at or now - timedelta(hours=1)
            self.test_data.setdefault('knowledge_assets', []).append(asset)

        video_result = await session.execute(
            select(OrganizationVideo).where(
                (OrganizationVideo.organization_id == demo_org.id) &
                (OrganizationVideo.title == "Ramp Finance Workflow Tour")
            )
        )
        video = video_result.scalar_one_or_none()
        if not video:
            legacy_video_result = await session.execute(
                select(OrganizationVideo).where(
                    (OrganizationVideo.organization_id == demo_org.id) &
                    (OrganizationVideo.original_filename == "hobbes-demo-workspace-tour.mp4")
                )
            )
            video = legacy_video_result.scalar_one_or_none()
        if not video:
            video = OrganizationVideo(
                organization_id=demo_org.id,
                original_filename="hobbes-demo-workspace-tour.mp4",
                title="Ramp Finance Workflow Tour",
                supabase_storage_path=f"knowledge_assets/{demo_org.id}/videos/hobbes-demo-workspace-tour.mp4",
                supabase_bucket_name="hobbes-demo-storage",
            )
            session.add(video)
            await session.flush()

        video.original_filename = "hobbes-demo-workspace-tour.mp4"
        video.title = "Ramp Finance Workflow Tour"
        video.description = "Seeded product tour used by the content library and demo agent for overview-style Ramp finance workflow walkthroughs."
        video.supabase_storage_path = f"knowledge_assets/{demo_org.id}/videos/hobbes-demo-workspace-tour.mp4"
        video.supabase_bucket_name = "hobbes-demo-storage"
        video.status = "ready"
        video.error_message = None
        video.duration_seconds = 24
        video.file_size_bytes = demo_video_size
        video.mime_type = "video/mp4"
        video.video_metadata = {
            "demo_mode": True,
            "media_url": demo_asset_url("videos/hobbes-demo-workspace-tour.mp4"),
            "thumbnail_url": demo_asset_url("thumbnails/hobbes-session-thumb.svg"),
            "source_note": "Bundled demo fixture for prepared snapshots.",
        }
        await session.flush()

        segmentation_result = await session.execute(
            select(VideoSegmentation).where(
                (VideoSegmentation.organization_video_id == video.id) &
                (VideoSegmentation.name == "Ramp seeded finance workflow segmentation")
            )
        )
        segmentation = segmentation_result.scalar_one_or_none()
        if not segmentation:
            segmentation = VideoSegmentation(
                organization_video_id=video.id,
                name="Ramp seeded finance workflow segmentation",
                segmentation_type="auto",
            )
            session.add(segmentation)
            await session.flush()
        segmentation.status = "completed"
        segmentation.error_message = None

        segment_rows = [
            {
                "segment_order": 0,
                "start_time_seconds": 0.0,
                "end_time_seconds": 6.0,
                "label": "Ramp dashboard overview",
                "description": "High-level operating view with Ramp demo volume, qualified finance buyers, and recent activity.",
                "visual_description": "Dashboard metrics and activity surface for startup finance buyer sessions.",
                "speech_transcript": "The Ramp workspace starts by showing account-level signal: who is evaluating spend controls, accounting sync, and procurement workflows.",
                "scene_text": "Dashboard, sessions, high intent, finance buyers",
                "tags": ["dashboard", "overview", "finance buyer intent"],
                "ai_context": "Use this segment when explaining the main dashboard or executive summary of Ramp buyer activity.",
                "content_type": "overview",
                "overview_position": 1,
            },
            {
                "segment_order": 1,
                "start_time_seconds": 6.0,
                "end_time_seconds": 12.0,
                "label": "Spend workflow sessions",
                "description": "Session-level evidence with transcripts, objections, topics, and follow-up actions for Ramp buyers.",
                "visual_description": "A session record with finance buyer questions, objections, summaries, and timeline context.",
                "speech_transcript": "Sessions show the evidence behind a buyer's intent so the AE can follow up on the right Ramp workflow.",
                "scene_text": "Sessions, spend controls, accounting sync, objections, transcript",
                "tags": ["sessions", "transcripts", "spend controls", "accounting"],
                "ai_context": "Use this segment when the buyer asks how Hobbes captures and reviews Ramp demo interactions.",
                "content_type": "demo",
                "overview_position": 2,
            },
            {
                "segment_order": 2,
                "start_time_seconds": 12.0,
                "end_time_seconds": 18.0,
                "label": "Finance buyer qualification",
                "description": "Prospect profiles with qualification state, account details, and repeated buying signals.",
                "visual_description": "People list and profile detail views for high-intent finance buyers.",
                "speech_transcript": "The People view rolls Ramp session activity up into buyer profiles so sales can prioritize the right finance teams.",
                "scene_text": "People, qualified, high intent, finance account profile",
                "tags": ["people", "qualification", "finance buyer intelligence"],
                "ai_context": "Use this segment when explaining buyer qualification, profiles, or sales prioritization.",
                "content_type": "demo",
                "overview_position": 3,
            },
            {
                "segment_order": 3,
                "start_time_seconds": 18.0,
                "end_time_seconds": 24.0,
                "label": "Ramp knowledge gaps and approved assets",
                "description": "Recurring unanswered questions connected to approved Ramp collateral and agent guidance.",
                "visual_description": "Knowledge gap analysis, content library assets, and active deck/video material.",
                "speech_transcript": "Knowledge gaps show what Ramp buyers keep asking and help teams improve the agent and approved content over time.",
                "scene_text": "Knowledge gaps, Ramp assets, accounting checklist, security packet, agent versions",
                "tags": ["knowledge gaps", "assets", "agent versions", "Ramp"],
                "ai_context": "Use this segment when explaining how Hobbes improves demos from repeated Ramp buyer questions.",
                "content_type": "tutorial",
                "overview_position": 4,
            },
        ]
        for segment_data in segment_rows:
            existing_segment_result = await session.execute(
                select(VideoSegment).where(
                    (VideoSegment.organization_video_id == video.id) &
                    (VideoSegment.segment_order == segment_data["segment_order"])
                )
            )
            segment = existing_segment_result.scalar_one_or_none()
            if not segment:
                segment = VideoSegment(
                    organization_video_id=video.id,
                    video_segmentation_id=segmentation.id,
                    start_time_seconds=segment_data["start_time_seconds"],
                    end_time_seconds=segment_data["end_time_seconds"],
                    segment_order=segment_data["segment_order"],
                )
                session.add(segment)
            for key, value in segment_data.items():
                setattr(segment, key, value)
            segment.video_segmentation_id = segmentation.id
            segment.thumbnail_url = demo_asset_url("thumbnails/hobbes-session-thumb.svg")
            segment.segment_type = "auto"
            segment.custom_metadata = {
                "demo_mode": True,
                "catalog_status": "active",
                "source": "seed_database",
            }

        deck_result = await session.execute(
            select(PresentationDeck).where(
                (PresentationDeck.organization_id == demo_org.id) &
                (PresentationDeck.filename == "Hobbes_Sales_Deck_01212026.pdf")
            )
        )
        deck = deck_result.scalar_one_or_none()
        if not deck:
            deck = PresentationDeck(
                organization_id=demo_org.id,
                filename="Hobbes_Sales_Deck_01212026.pdf",
                title="Hobbes Sales Deck",
                total_slides=6,
                storage_path=f"knowledge_assets/{demo_org.id}/decks/Hobbes_Sales_Deck_01212026.pdf",
                is_active=True,
            )
            session.add(deck)
            await session.flush()
        deck.title = "Ramp Finance Automation Deck"
        deck.description = "Seeded representative sales deck for a synthetic Ramp workspace covering spend controls, expense automation, procurement, bill pay, accounting sync, and security review."
        deck.total_slides = 6
        deck.storage_path = f"knowledge_assets/{demo_org.id}/decks/Hobbes_Sales_Deck_01212026.pdf"
        deck.is_active = True
        await session.flush()

        slide_rows = [
            (1, "Finance automation", "Positioning slide for Ramp-style spend management across cards, expenses, bill pay, procurement, and accounting sync.", ["Corporate cards", "Expense automation", "Accounting sync"], "Opening slide with Ramp positioning and spend management narrative.", ["positioning", "overview"], "Use when introducing the synthetic Ramp workspace."),
            (2, "Why startups need Ramp", "Problem framing around scattered spend, manual controls, and slow month-end close.", ["Spend is scattered", "Controls are manual", "Close takes too long"], "Three-column problem framing slide.", ["pain", "spend", "finance operations"], "Use when explaining why finance teams evaluate Ramp."),
            (3, "The finance loop", "Explains the control, automate, sync loop across employee spend, expenses, and accounting.", ["Control spend", "Automate expenses", "Sync accounting"], "Loop diagram connecting spend controls to finance automation.", ["finance loop", "automation"], "Use when explaining the core operating model."),
            (4, "Finance workflow intelligence", "Shows what Ramp buyers ask about and how sessions support AE follow-up.", ["Policies and approvals", "Accounting stack", "Security requirements"], "Workflow intelligence slide with finance buyer questions and follow-up details.", ["sessions", "finance intelligence"], "Use when discussing session review or follow-up workflows."),
            (5, "Operational controls", "Covers card policies, approved spend, accounting sync, and security review.", ["Card policies", "Approved spend", "Accounting sync"], "Control plane slide for finance operators.", ["controls", "assets", "governance"], "Use when discussing deployment, control, and enablement."),
            (6, "What finance buyers reveal", "Summarizes the qualified finance workflow packet produced after a high-intent interaction.", ["Workflow summary", "Accounting stack", "Slack alert", "Suggested follow-up"], "Outcome slide showing the record of finance buyer intent and next actions.", ["handoff", "qualified lead"], "Use when explaining sales outcomes and follow-up quality."),
        ]
        for slide_number, title, summary, key_points, visual_description, topics, use_case in slide_rows:
            existing_slide_result = await session.execute(
                select(PresentationSlide).where(
                    (PresentationSlide.deck_id == deck.id) &
                    (PresentationSlide.slide_number == slide_number)
                )
            )
            slide = existing_slide_result.scalar_one_or_none()
            if not slide:
                slide = PresentationSlide(
                    deck_id=deck.id,
                    slide_number=slide_number,
                    image_url=demo_asset_url(f"decks/hobbes-sales-deck-01212026/slide-{slide_number:02d}.svg"),
                    title=title,
                    content_summary=summary,
                    key_points=key_points,
                    visual_description=visual_description,
                    topics=topics,
                    use_case=use_case,
                )
                session.add(slide)
            slide.image_url = demo_asset_url(f"decks/hobbes-sales-deck-01212026/slide-{slide_number:02d}.svg")
            slide.title = title
            slide.content_summary = summary
            slide.key_points = key_points
            slide.visual_description = visual_description
            slide.topics = topics
            slide.use_case = use_case

        agent_result = await session.execute(
            select(SalesAgent).where(SalesAgent.organization_id == demo_org.id)
        )
        agent = agent_result.scalar_one_or_none()
        if not agent:
            agent = SalesAgent(
                organization_id=demo_org.id,
                created_by_user_id=demo_user.id,
                name="Ramp Demo Agent",
                is_active=True,
            )
            session.add(agent)
            await session.flush()

        agent.name = "Ramp Demo Agent"
        agent.description = "AI sales engineer configured for a synthetic Ramp workspace inside the Hobbes demo tenant."
        agent.recap_email = "sales@ramp.example.com"
        agent.entry_modal_title = "Experience Ramp"
        agent.entry_modal_description = "See how Ramp helps finance teams control spend, automate expense workflows, and prepare cleaner month-end close."
        agent.entry_modal_button_text = "Start demo"
        agent.lead_capture_name = "required"
        agent.lead_capture_email = "required"
        agent.lead_capture_business = "optional"
        agent.demo_slug = agent.demo_slug or "hobbes-demo"
        agent.staging_slug = agent.staging_slug or "hobbes-demo-staging"
        agent.background_screenshot_url = demo_asset_url("thumbnails/hobbes-session-thumb.svg")
        agent.sticky_trigger_icon_url = demo_asset_url("thumbnails/hobbes-session-thumb.svg")
        agent.sticky_trigger_thumbnail_url = demo_asset_url("thumbnails/hobbes-session-thumb.svg")
        agent.sticky_trigger_text = "Ask Ramp"
        agent.voice_settings = {
            "provider": "cartesia",
            "voice_id": "demo-ae-voice",
            "mode": "mock_when_unconfigured",
            "speaking_style": "consultative_ae",
        }
        agent.generation_status = "completed"
        agent.generation_input_url = "https://ramp.example.com"
        agent.generation_completed_at = now - timedelta(hours=3)
        prompt_config_result = await session.execute(
            select(SalesAgentPromptConfig).where(
                SalesAgentPromptConfig.sales_agent_id == agent.id
            )
        )
        prompt_config = prompt_config_result.scalar_one_or_none()
        if not prompt_config:
            prompt_config = SalesAgentPromptConfig(sales_agent_id=agent.id)
            session.add(prompt_config)
        prompt_config.tone = "consultative"
        prompt_config.response_style = "guided_demo"
        prompt_config.conversation_control_mode = "buyer_led"
        prompt_config.use_documentation = True
        prompt_config.use_active_deck = True
        prompt_config.use_all_videos = True
        prompt_config.agent_name = "Ramp"
        prompt_config.company_name = "Ramp"
        prompt_config.contact_email = "sales@ramp.example.com"
        prompt_config.calendar_link = "https://cal.example.com/ramp-demo"
        prompt_config.pricing_summary = "Do not quote unapproved numbers. Offer a pricing walkthrough and route high-intent buyers to Ramp sales."
        prompt_config.pricing_disclosure_status = "sales_assisted"
        prompt_config.competitor_positioning = "Position against legacy expense tools and manual card programs by emphasizing spend controls, accounting automation, procurement workflows, and faster finance operations."
        prompt_config.icp_criteria = "Startups and mid-market finance teams with growing employee spend, distributed teams, manual reimbursements, vendor sprawl, and QuickBooks, NetSuite, or Sage Intacct accounting workflows."
        prompt_config.features = "- Corporate cards and spend controls\n- Expense automation and receipt capture\n- Bill pay and procurement workflows\n- Accounting integrations and GL mapping\n- Audit logs, approvals, and role-based controls"
        prompt_config.use_cases = "- Roll out cards safely to employees\n- Automate expense review and reimbursement\n- Centralize vendor approvals and bill pay\n- Sync clean spend data into accounting systems"
        prompt_config.privacy_compliance = "Reference the seeded security packet for SOC 2, financial data handling, role-based access, retention, audit logs, and DPA questions."
        prompt_config.company_prompt_body = (
            "Ramp helps finance teams control spend, automate expenses, manage bill pay and procurement, and sync clean data into accounting systems. "
            "Run lightweight discovery, choose the right finance workflow, lead the walkthrough, and use seeded knowledge assets when pricing, accounting integration, procurement, or security questions arise."
        )
        prompt_config.tools_policy_prompt = (
            "Use search_knowledge_base before answering detailed pricing, security, retention, accounting integration, card policy, bill pay, or procurement questions. "
            "Use create_crm_handoff for qualified buyers and send_slack_alert for high-intent or blocked sessions."
        )
        prompt_config.prompt_block_migration_metadata = {
            "demo_mode": True,
            "active_prompt_name": DEMO_PROMPT_NAME,
            "mocked_services": ["langfuse", "slack", "crm", "hyperspell", "asset_processing"],
        }

        existing_voice_revision_result = await session.execute(
            select(SalesAgentVoiceRevision).where(
                SalesAgentVoiceRevision.sales_agent_id == agent.id
            ).limit(1)
        )
        if not existing_voice_revision_result.scalar_one_or_none():
            session.add(SalesAgentVoiceRevision(
                sales_agent_id=agent.id,
                organization_id=demo_org.id,
                changed_by_user_id=demo_user.id,
                voice_settings=agent.voice_settings,
            ))

        prompt_versions = [
            (
                3,
                "production",
                "Live prompt uses buyer-led finance discovery, Ramp knowledge asset lookup, and explicit handoffs for pricing/security blockers.",
                "Production version used by the demo widget. It instructs the agent to discover company stage, finance stack, spend workflows, and buyer urgency; choose the right Ramp demo track; explain value after visible state changes; use seeded assets for detailed answers; and create CRM/Slack mock handoffs for high-intent sessions.",
            ),
            (
                4,
                "staging",
                "Draft update tightens accounting integration handling and adds stronger security packet routing.",
                "Staging version prepared after reviewing Ravi and Elena's sessions. It adds more specific QuickBooks-to-NetSuite integration checklist usage and clearer DPA/security packet escalation language.",
            ),
        ]
        for version, source_type, summary, full_summary in prompt_versions:
            existing_prompt_result = await session.execute(
                select(PromptVersionMetadata).where(
                    (PromptVersionMetadata.organization_id == demo_org.id) &
                    (PromptVersionMetadata.prompt_name == DEMO_PROMPT_NAME) &
                    (PromptVersionMetadata.version == version)
                )
            )
            prompt_metadata = existing_prompt_result.scalar_one_or_none()
            if not prompt_metadata:
                session.add(PromptVersionMetadata(
                    organization_id=demo_org.id,
                    created_by_user_id=demo_user.id,
                    prompt_name=DEMO_PROMPT_NAME,
                    version=version,
                    created_by=demo_user.display_name or demo_user.email,
                    summary=summary,
                    full_summary=full_summary,
                    source_type=f"demo_{source_type}",
                ))
            else:
                prompt_metadata.summary = summary
                prompt_metadata.full_summary = full_summary
                prompt_metadata.source_type = f"demo_{source_type}"
                prompt_metadata.created_by_user_id = demo_user.id
                prompt_metadata.created_by = demo_user.display_name or demo_user.email

        slack_result = await session.execute(
            select(SlackIntegration).where(SlackIntegration.organization_id == demo_org.id)
        )
        slack = slack_result.scalar_one_or_none()
        if not slack:
            slack = SlackIntegration(
                organization_id=demo_org.id,
                slack_team_id="TDEMOHOBBES",
                bot_token="demo-mock-slack-token",
            )
            session.add(slack)
        slack.slack_team_name = "Ramp Demo Workspace"
        slack.bot_user_id = "UDEMORAMPBOT"
        slack.notification_channel_id = "CDEMOALERTS"
        slack.notification_channel_name = "#demo-qualified-leads"
        slack.mention_channel_id = "CDEMOREVOPS"
        slack.mention_channel_name = "#revops"
        slack.notify_on_qualified = True
        slack.notify_on_high_intent = True
        slack.notify_on_booked = True
        slack.digest_enabled = True
        slack.digest_frequency = "daily"
        slack.digest_channel_id = "CDEMODIGEST"
        slack.digest_channel_name = "#demo-digest"
        slack.digest_time_utc = "16:00"
        slack.installed_by_user_id = demo_user.id

        await session.commit()
        print(
            "✅ Demo tenant ready "
            f"(assets={created_assets}, pages={created_pages}, video_segments=4, deck_slides=6, "
            "agent=1, prompt_versions=2, slack=mocked)"
        )

    async def seed_session_data(self, session: AsyncSession):
        """Create test session recordings and transcripts."""
        print("💬 Creating session data...")

        sessions_data = [
            {
                "legacy_firestore_id": "session_acme_customer1",
                "organization_id": self.test_data['organizations'][0].id,
                "display_id": str(uuid4())[:8],
                "name": "Jordan Lee",
                "email": "customer1@example.com",
                "business": "Acme Trial Account",
                "session_type": "chat",
                "status": "completed",
                "analysis_status": "completed",
                "start_time": datetime.now(timezone.utc) - timedelta(hours=2),
                "end_time": datetime.now(timezone.utc) - timedelta(hours=1, minutes=45),
                "watched": False
            },
            {
                "legacy_firestore_id": "session_acme_customer2",
                "organization_id": self.test_data['organizations'][0].id,
                "display_id": str(uuid4())[:8],
                "name": "Taylor Smith",
                "email": "customer2@example.com",
                "business": "Acme Evaluation",
                "session_type": "chat",
                "status": "completed",
                "analysis_status": "pending",
                "start_time": datetime.now(timezone.utc) - timedelta(hours=1),
                "watched": False
            },
            {
                "legacy_firestore_id": "session_hobbes_demo_pricing",
                "organization_id": self.test_data['organizations'][3].id,
                "display_id": "RAMP01",
                "name": "Maya Chen",
                "email": "maya.chen@lumora-demo.com",
                "phone": "+1-415-555-0131",
                "business": "Lumora AI",
                "session_type": "chat",
                "status": "completed",
                "analysis_status": "completed",
                "analysis_timestamp": datetime.now(timezone.utc) - timedelta(hours=4, minutes=45),
                "start_time": datetime.now(timezone.utc) - timedelta(hours=5),
                "end_time": datetime.now(timezone.utc) - timedelta(hours=4, minutes=42),
                "watched": False,
                "langfuse_trace_id": "demo-trace-ramp-pricing"
            },
            {
                "legacy_firestore_id": "session_hobbes_demo_integrations",
                "organization_id": self.test_data['organizations'][3].id,
                "display_id": "RAMP02",
                "name": "Ravi Patel",
                "email": "ravi.patel@atlaslabs-demo.com",
                "phone": "+1-212-555-0186",
                "business": "Atlas Labs",
                "session_type": "voice",
                "status": "completed",
                "analysis_status": "completed",
                "analysis_timestamp": datetime.now(timezone.utc) - timedelta(days=1, hours=1),
                "start_time": datetime.now(timezone.utc) - timedelta(days=1, hours=2),
                "end_time": datetime.now(timezone.utc) - timedelta(days=1, hours=1, minutes=39),
                "watched": True,
                "langfuse_trace_id": "demo-trace-ramp-accounting-integrations",
                "audio_duration_seconds": 1260
            },
            {
                "legacy_firestore_id": "session_hobbes_demo_security",
                "organization_id": self.test_data['organizations'][3].id,
                "display_id": "RAMP03",
                "name": "Elena Garcia",
                "email": "elena.garcia@cobaltbiotech-demo.com",
                "business": "Cobalt Biotech",
                "session_type": "chat",
                "status": "completed",
                "analysis_status": "completed",
                "analysis_timestamp": datetime.now(timezone.utc) - timedelta(days=3, minutes=30),
                "start_time": datetime.now(timezone.utc) - timedelta(days=3, hours=1),
                "end_time": datetime.now(timezone.utc) - timedelta(days=3, minutes=38),
                "watched": False,
                "langfuse_trace_id": "demo-trace-ramp-security"
            }
        ]

        for session_data in sessions_data:
            result = await session.execute(
                select(SessionRecording).where(
                    SessionRecording.legacy_firestore_id == session_data["legacy_firestore_id"]
                )
            )
            existing_recording = result.scalar_one_or_none()

            if existing_recording:
                print(f"   ⚠️  Session {session_data['legacy_firestore_id']} already exists, updating")
                for key, value in session_data.items():
                    setattr(existing_recording, key, value)
                self.test_data.setdefault('session_recordings', []).append(existing_recording)
            else:
                recording = SessionRecording(**session_data)
                session.add(recording)
                self.test_data.setdefault('session_recordings', []).append(recording)

        await session.commit()

        # Add transcript entries for first session
        transcript_entries_by_legacy_id = {
            "session_acme_customer1": [
                {
                    "sequence_number": 0,
                    "speaker": "copilot",
                    "text": "Hello! Welcome to Acme Support. How can I help you today?",
                    "timestamp_offset_seconds": 0,
                    "has_snapshot": False
                },
                {
                    "sequence_number": 1,
                    "speaker": "user",
                    "text": "I need help setting up my account",
                    "timestamp_offset_seconds": 5,
                    "has_snapshot": False
                },
                {
                    "sequence_number": 2,
                    "speaker": "copilot",
                    "text": "I'd be happy to help you set up your account. Let me guide you through the process.",
                    "timestamp_offset_seconds": 10,
                    "has_snapshot": False
                }
            ],
            "session_hobbes_demo_pricing": [
                {
                    "sequence_number": 0,
                    "speaker": "copilot",
                    "text": "Welcome to Ramp. Are you evaluating corporate cards, expense automation, bill pay, or procurement workflows first?",
                    "timestamp_offset_seconds": 0,
                    "has_snapshot": False
                },
                {
                    "sequence_number": 1,
                    "speaker": "user",
                    "text": "We are 180 people, mostly remote, and need better card controls before we open spend to every department.",
                    "timestamp_offset_seconds": 18,
                    "has_snapshot": False
                },
                {
                    "sequence_number": 2,
                    "speaker": "copilot",
                    "text": "Ramp can help finance teams set card limits, approval policies, merchant restrictions, and accounting sync rules by team or employee.",
                    "timestamp_offset_seconds": 39,
                    "has_snapshot": False
                },
                {
                    "sequence_number": 3,
                    "speaker": "user",
                    "text": "I need to understand pricing, implementation effort, and whether this works with our NetSuite rollout.",
                    "timestamp_offset_seconds": 72,
                    "has_snapshot": False
                }
            ],
            "session_hobbes_demo_integrations": [
                {
                    "sequence_number": 0,
                    "speaker": "user",
                    "text": "We close in QuickBooks today but are moving to NetSuite next quarter. Can Ramp support us during that transition?",
                    "timestamp_offset_seconds": 0,
                    "has_snapshot": False
                },
                {
                    "sequence_number": 1,
                    "speaker": "copilot",
                    "text": "Ramp can help map categories, vendors, reimbursements, receipts, and card transactions into the accounting system you configure. A NetSuite cutover plan should be reviewed with implementation.",
                    "timestamp_offset_seconds": 31,
                    "has_snapshot": False
                },
                {
                    "sequence_number": 2,
                    "speaker": "user",
                    "text": "Please send the accounting integration checklist and explain how GL category mapping works.",
                    "timestamp_offset_seconds": 94,
                    "has_snapshot": False
                }
            ],
            "session_hobbes_demo_security": [
                {
                    "sequence_number": 0,
                    "speaker": "user",
                    "text": "Our security team needs details on SOC 2, employee financial data access, and audit logs.",
                    "timestamp_offset_seconds": 0,
                    "has_snapshot": False
                },
                {
                    "sequence_number": 1,
                    "speaker": "copilot",
                    "text": "I can summarize the standard security posture and flag the detailed finance data retention policy for follow-up with your account team.",
                    "timestamp_offset_seconds": 21,
                    "has_snapshot": False
                },
                {
                    "sequence_number": 2,
                    "speaker": "user",
                    "text": "We also need a DPA and details on role-based access before procurement can approve.",
                    "timestamp_offset_seconds": 58,
                    "has_snapshot": False
                }
            ]
        }

        created_transcript_count = 0
        recordings_by_legacy_id = {
            recording.legacy_firestore_id: recording
            for recording in self.test_data.get('session_recordings', [])
            if recording.legacy_firestore_id
        }
        for legacy_id, transcript_entries in transcript_entries_by_legacy_id.items():
            recording = recordings_by_legacy_id.get(legacy_id)
            if not recording:
                continue

            existing_result = await session.execute(
                select(SessionTranscriptEntry).where(
                    SessionTranscriptEntry.session_recording_id == recording.id
                )
            )
            for existing_entry in existing_result.scalars().all():
                await session.delete(existing_entry)

            for entry_data in transcript_entries:
                entry = SessionTranscriptEntry(
                    session_recording_id=recording.id,
                    sequence_number=entry_data["sequence_number"],
                    speaker=entry_data["speaker"],
                    text=entry_data["text"],
                    timestamp=recording.start_time + timedelta(seconds=entry_data["timestamp_offset_seconds"]),
                    has_snapshot=entry_data["has_snapshot"]
                )
                session.add(entry)
                created_transcript_count += 1

        await session.commit()
        print(f"✅ Created {len(sessions_data)} session recordings with {created_transcript_count} transcript entries")

    async def seed_sales_analytics(self, session: AsyncSession):
        """Create demo sales analytics rows that power Sessions and People detail views."""
        print("📈 Creating sales analytics demo data...")

        demo_org_id = self.test_data['organizations'][3].id
        now = datetime.now(timezone.utc)
        recordings_by_legacy_id = {
            recording.legacy_firestore_id: recording
            for recording in self.test_data.get('session_recordings', [])
            if recording.legacy_firestore_id
        }

        analytics_by_legacy_id = {
            "session_hobbes_demo_pricing": {
                "diagnostics": {
                    "utm_source": "google",
                    "utm_medium": "paid_search",
                    "utm_campaign": "startup-spend-management",
                    "landing_page_url": "https://ramp.example.com/startups",
                    "referrer_url": "https://google.com",
                    "device": "Desktop",
                    "browser": "Chrome",
                    "os": "macOS",
                    "geo_country": "US",
                    "geo_region": "CA",
                    "geo_city": "San Francisco",
                },
                "summary": {
                    "email": "maya.chen@lumora-demo.com",
                    "primary_intent": "Evaluate Ramp for corporate card rollout, spend controls, pricing, and NetSuite implementation.",
                    "summary_markdown": (
                        "Maya is evaluating Ramp for Lumora AI as the company expands card access across a 180-person remote team.\n\n"
                        "- Strong interest in card controls, approval policies, department budgets, and NetSuite implementation.\n"
                        "- Pricing and implementation effort are the main unresolved blockers.\n"
                        "- Recommended follow-up is a pricing walkthrough and spend-control workflow review."
                    ),
                    "summary_plaintext": "High-intent Ramp pricing and spend-control evaluation for Lumora AI.",
                    "summary_bullets": [
                        "High-intent finance buyer evaluating corporate cards and spend controls",
                        "Asked about pricing, implementation effort, and NetSuite rollout",
                        "Next step is pricing and policy workflow walkthrough",
                    ],
                    "qualification_status": "qualified",
                    "updated_qualification_status": "qualified",
                    "qualification_reason": "Clear finance pain, active card rollout, accounting integration need, and executive urgency.",
                    "booked_status": "booked",
                    "session_status": "active",
                    "classification_source": "seed_demo",
                    "classification_version": 1,
                    "classified_at": now - timedelta(hours=4, minutes=35),
                    "qualification_stage": "sql",
                    "budget_range": "$50k-$100k",
                    "timeline": "Pilot decision this quarter",
                    "decision_maker_role": "VP Finance",
                    "is_decision_maker": True,
                    "buying_intent": "high",
                    "engagement_level": "highly_engaged",
                    "sentiment": "positive",
                    "confidence_score": 0.94,
                    "next_steps": [
                        "Send pricing and packaging overview",
                        "Show card controls and department policy workflow",
                        "Schedule NetSuite implementation scoping call",
                    ],
                },
                "timeline": [
                    ("introduction", "Maya frames a card rollout and remote-team spend-control problem.", 0, ["corporate cards", "spend controls"]),
                    ("discovery", "Buyer confirms NetSuite rollout and asks how card policies map to departments.", 42, ["NetSuite", "approval policies"]),
                    ("pricing", "Pricing and implementation effort becomes the main unresolved question.", 72, ["pricing", "implementation"]),
                    ("close", "Assistant recommends a pricing walkthrough and NetSuite scoping call.", 815, ["next steps"]),
                ],
                "topics": [
                    ("Corporate card controls", "high", 260, "shown"),
                    ("Pricing and packaging", "high", 210, "blocker"),
                    ("NetSuite implementation", "medium", 180, "shown"),
                ],
                "objections": [
                    ("price", "Needs clarity on pricing, implementation effort, and which package supports NetSuite rollout.", "blocker", False, "Escalated pricing-packaging follow-up to sales.", 72),
                ],
                "tools": [
                    ("qualify_lead", {"qualification": "qualified", "buying_intent": "high"}, 2),
                    ("search_knowledge_base", {
                        "query": "pricing packaging corporate cards NetSuite implementation",
                        "matches": [
                            {
                                "title": "Ramp Pricing and Packaging One-Pager",
                                "url": demo_asset_url("sales/pricing-packaging-one-pager.md"),
                            }
                        ],
                    }, 3),
                    ("create_crm_handoff", {"crm": "salesforce", "status": "mock_queued_for_ramp_sales", "product_area": "cards_and_spend_controls"}, 4),
                    ("send_slack_alert", {"channel": "#demo-qualified-leads", "status": "mock_sent"}, 5),
                ],
            },
            "session_hobbes_demo_integrations": {
                "diagnostics": {
                    "utm_source": "linkedin",
                    "utm_medium": "paid_social",
                    "utm_campaign": "accounting-automation",
                    "landing_page_url": "https://ramp.example.com/accounting-automation",
                    "device": "Desktop",
                    "browser": "Edge",
                    "os": "Windows",
                    "geo_country": "US",
                    "geo_region": "NY",
                    "geo_city": "New York",
                },
                "summary": {
                    "email": "ravi.patel@atlaslabs-demo.com",
                    "primary_intent": "Understand QuickBooks-to-NetSuite transition support, GL mapping, reimbursements, and accounting sync reliability.",
                    "summary_markdown": (
                        "Ravi is planning a finance stack migration and wants confidence Ramp can bridge the transition.\n\n"
                        "- Current accounting system is QuickBooks, with NetSuite migration next quarter.\n"
                        "- Asked for GL category mapping, receipt sync, reimbursement handling, and export reliability.\n"
                        "- Needs an accounting integration checklist before technical approval."
                    ),
                    "summary_plaintext": "Accounting migration evaluation with implementation checklist needs.",
                    "summary_bullets": [
                        "QuickBooks today, NetSuite next quarter",
                        "Asked for GL mapping and reimbursement sync details",
                        "Needs accounting integration checklist",
                    ],
                    "qualification_status": "qualified",
                    "updated_qualification_status": "qualified",
                    "qualification_reason": "Finance systems evaluator with active accounting migration and clear integration requirements.",
                    "booked_status": "not_booked",
                    "session_status": "active",
                    "classification_source": "seed_demo",
                    "classification_version": 1,
                    "classified_at": now - timedelta(days=1),
                    "qualification_stage": "mql",
                    "budget_range": "$25k-$75k",
                    "timeline": "NetSuite migration next quarter",
                    "decision_maker_role": "Director of Finance Systems",
                    "is_decision_maker": False,
                    "buying_intent": "medium",
                    "engagement_level": "engaged",
                    "sentiment": "neutral",
                    "confidence_score": 0.86,
                    "next_steps": [
                        "Send accounting integration checklist",
                        "Confirm NetSuite category mapping workflow",
                        "Share reimbursement and receipt sync guidance",
                    ],
                },
                "timeline": [
                    ("discovery", "Ravi describes the QuickBooks-to-NetSuite migration plan.", 0, ["QuickBooks", "NetSuite"]),
                    ("demo", "Assistant explains transaction, receipt, reimbursement, and category sync.", 31, ["accounting sync", "GL mapping"]),
                    ("objection", "Buyer asks for export reliability and cutover specifics.", 94, ["NetSuite", "cutover"]),
                ],
                "topics": [
                    ("QuickBooks migration", "high", 300, "needs_shown"),
                    ("NetSuite GL mapping", "medium", 220, "needs_shown"),
                    ("Reimbursement sync", "medium", 120, "blocker"),
                ],
                "objections": [
                    ("integration", "Needs confidence that Ramp can support QuickBooks and NetSuite during transition.", "concern", True, "Positioned an accounting integration checklist and implementation review.", 94),
                ],
                "tools": [
                    ("search_knowledge_base", {
                        "query": "QuickBooks NetSuite accounting integration checklist",
                        "matches": [
                            {
                                "title": "Accounting Integration Checklist",
                                "url": demo_asset_url("product/crm-migration-checklist.md"),
                            }
                        ],
                    }, 1),
                    ("create_crm_handoff", {"crm": "salesforce", "status": "mock_needs_accounting_mapping_review", "product_area": "accounting_automation"}, 2),
                ],
            },
            "session_hobbes_demo_security": {
                "diagnostics": {
                    "utm_source": "organic",
                    "utm_medium": "search",
                    "utm_campaign": "security-review",
                    "landing_page_url": "https://ramp.example.com/security",
                    "device": "Laptop",
                    "browser": "Safari",
                    "os": "macOS",
                    "geo_country": "US",
                    "geo_region": "TX",
                    "geo_city": "Austin",
                },
                "summary": {
                    "email": "elena.garcia@cobaltbiotech-demo.com",
                    "primary_intent": "Validate Ramp security, role-based access, audit logs, retention, and procurement requirements.",
                    "summary_markdown": (
                        "Elena is evaluating Ramp for a healthcare-adjacent biotech company and needs security documentation.\n\n"
                        "- Asked about SOC 2, role-based access, audit logs, retention, and DPA process.\n"
                        "- The assistant answered generally but could not provide procurement-ready details.\n"
                        "- Follow-up should include security packet, DPA, and retention policy links."
                    ),
                    "summary_plaintext": "Finance security and procurement evaluation with DPA requirements.",
                    "summary_bullets": [
                        "Needs SOC 2 and financial data retention details",
                        "Asked about role-based access and audit logs",
                        "Requires DPA before procurement approval",
                    ],
                    "qualification_status": "unknown",
                    "updated_qualification_status": "qualified",
                    "qualification_reason": "Strong finance operations fit but blocked by security and procurement process.",
                    "booked_status": "not_booked",
                    "session_status": "active",
                    "classification_source": "seed_demo",
                    "classification_version": 1,
                    "classified_at": now - timedelta(days=3),
                    "qualification_stage": "mql",
                    "budget_range": "$100k+",
                    "timeline": "Security review before next budget cycle",
                    "decision_maker_role": "Controller and Security Review Owner",
                    "is_decision_maker": True,
                    "buying_intent": "high",
                    "engagement_level": "engaged",
                    "sentiment": "mixed",
                    "confidence_score": 0.82,
                    "next_steps": [
                        "Send security packet",
                        "Share finance data retention policy",
                        "Route DPA request to legal",
                    ],
                },
                "timeline": [
                    ("discovery", "Elena raises security review requirements.", 0, ["security", "SOC 2"]),
                    ("objection", "Retention, role-based access, and audit log details are requested.", 21, ["retention", "RBAC", "audit logs"]),
                    ("close", "DPA is identified as a procurement prerequisite.", 58, ["DPA", "procurement"]),
                ],
                "topics": [
                    ("SOC 2", "high", 160, "needs_shown"),
                    ("Financial data retention", "high", 190, "blocker"),
                    ("DPA process", "high", 110, "blocker"),
                ],
                "objections": [
                    ("trust", "Needs security packet, DPA, RBAC, and audit log details before procurement can approve.", "blocker", False, "Flagged for account team follow-up.", 58),
                ],
                "tools": [
                    ("search_knowledge_base", {
                        "query": "SOC 2 financial data retention DPA role based access audit logs",
                        "matches": [
                            {
                                "title": "Ramp Security and Compliance Packet",
                                "url": demo_asset_url("security/soc2-security-packet.md"),
                            },
                            {
                                "title": "Spend Data Retention FAQ",
                                "url": demo_asset_url("security/data-retention-faq.md"),
                            },
                        ],
                    }, 2),
                    ("handoff_to_sales", {"reason": "security_packet_request", "priority": "high", "status": "mock_routed"}, 3),
                    ("send_slack_alert", {"channel": "#demo-qualified-leads", "status": "mock_sent"}, 4),
                ],
            },
        }

        created_counts = {
            "diagnostics": 0,
            "summaries": 0,
            "timeline": 0,
            "topics": 0,
            "objections": 0,
            "tools": 0,
        }

        for legacy_id, analytics in analytics_by_legacy_id.items():
            recording = recordings_by_legacy_id.get(legacy_id)
            if not recording:
                continue

            existing = await session.execute(
                select(SessionDiagnostics).where(SessionDiagnostics.session_recording_id == recording.id)
            )
            if not existing.scalar_one_or_none():
                session.add(SessionDiagnostics(
                    session_recording_id=recording.id,
                    organization_id=demo_org_id,
                    **analytics["diagnostics"],
                ))
                created_counts["diagnostics"] += 1

            existing = await session.execute(
                select(SessionSalesSummary).where(SessionSalesSummary.session_recording_id == recording.id)
            )
            if not existing.scalar_one_or_none():
                session.add(SessionSalesSummary(
                    session_recording_id=recording.id,
                    organization_id=demo_org_id,
                    **analytics["summary"],
                ))
                created_counts["summaries"] += 1

            existing = await session.execute(
                select(SessionConversationTimeline).where(
                    SessionConversationTimeline.session_recording_id == recording.id
                ).limit(1)
            )
            if not existing.scalar_one_or_none():
                for index, (milestone_type, description, offset_s, features) in enumerate(analytics["timeline"], start=1):
                    session.add(SessionConversationTimeline(
                        session_recording_id=recording.id,
                        sequence_order=index,
                        milestone_type=milestone_type,
                        description=description,
                        timestamp_offset_s=offset_s,
                        features_mentioned=features,
                    ))
                    created_counts["timeline"] += 1

            existing = await session.execute(
                select(SessionTopics).where(SessionTopics.session_recording_id == recording.id).limit(1)
            )
            if not existing.scalar_one_or_none():
                for topic, interest_level, time_discussed_s, outcome in analytics["topics"]:
                    session.add(SessionTopics(
                        session_recording_id=recording.id,
                        topic=topic,
                        interest_level=interest_level,
                        time_discussed_s=time_discussed_s,
                        outcome=outcome,
                    ))
                    created_counts["topics"] += 1

            existing = await session.execute(
                select(SessionObjections).where(SessionObjections.session_recording_id == recording.id).limit(1)
            )
            if not existing.scalar_one_or_none():
                for objection_type, description, severity, handled, resolution_notes, offset_s in analytics["objections"]:
                    session.add(SessionObjections(
                        session_recording_id=recording.id,
                        objection_type=objection_type,
                        description=description,
                        severity=severity,
                        handled=handled,
                        resolution_notes=resolution_notes,
                        timestamp_offset_s=offset_s,
                    ))
                    created_counts["objections"] += 1

            existing = await session.execute(
                select(SessionToolCall).where(SessionToolCall.session_recording_id == recording.id).limit(1)
            )
            if not existing.scalar_one_or_none():
                for tool_name, outputs_json, sequence in analytics["tools"]:
                    session.add(SessionToolCall(
                        session_recording_id=recording.id,
                        call_id=recording.id,
                        tool_name=tool_name,
                        status="success",
                        outputs_json=outputs_json,
                        sequence=sequence,
                        duration_ms=340,
                    ))
                    created_counts["tools"] += 1

        await session.commit()
        print(
            "✅ Created sales analytics demo rows "
            f"(summaries={created_counts['summaries']}, timeline={created_counts['timeline']}, "
            f"topics={created_counts['topics']}, objections={created_counts['objections']}, "
            f"tools={created_counts['tools']}, diagnostics={created_counts['diagnostics']})"
        )

    async def seed_people_profiles(self, session: AsyncSession):
        """Create demo people profiles for the People section."""
        print("🧑‍💼 Creating people profiles...")

        demo_org_id = self.test_data['organizations'][3].id
        now = datetime.now(timezone.utc)
        people_data = [
            {
                "organization_id": demo_org_id,
                "email": "maya.chen@lumora-demo.com",
                "name": "Maya Chen",
                "phone": "+1-415-555-0131",
                "business": "Lumora AI",
                "account_domain": "lumora-demo.com",
                "total_sessions": 3,
                "first_seen_at": now - timedelta(days=21),
                "last_seen_at": now - timedelta(hours=4, minutes=42),
                "total_time_spent_seconds": 3280,
                "first_source": "Paid Search",
                "last_source": "Demo Chat",
                "last_location": "San Francisco, CA",
                "qualification_status": "qualified",
                "updated_qualification_status": "qualified",
                "buying_intent": "high",
                "summary_markdown": "VP Finance evaluating a broader card rollout with strong interest in spend controls, pricing, and NetSuite implementation planning."
            },
            {
                "organization_id": demo_org_id,
                "email": "ravi.patel@atlaslabs-demo.com",
                "name": "Ravi Patel",
                "phone": "+1-212-555-0186",
                "business": "Atlas Labs",
                "account_domain": "atlaslabs-demo.com",
                "total_sessions": 2,
                "first_seen_at": now - timedelta(days=12),
                "last_seen_at": now - timedelta(days=1, hours=1, minutes=39),
                "total_time_spent_seconds": 2140,
                "first_source": "LinkedIn",
                "last_source": "Voice Demo",
                "last_location": "New York, NY",
                "qualification_status": "qualified",
                "updated_qualification_status": "qualified",
                "buying_intent": "medium",
                "summary_markdown": "Finance systems evaluator focused on QuickBooks-to-NetSuite migration, GL mapping, reimbursements, and accounting sync reliability."
            },
            {
                "organization_id": demo_org_id,
                "email": "elena.garcia@cobaltbiotech-demo.com",
                "name": "Elena Garcia",
                "business": "Cobalt Biotech",
                "account_domain": "cobaltbiotech-demo.com",
                "total_sessions": 1,
                "first_seen_at": now - timedelta(days=3, hours=1),
                "last_seen_at": now - timedelta(days=3, minutes=38),
                "total_time_spent_seconds": 1320,
                "first_source": "Organic",
                "last_source": "Demo Chat",
                "last_location": "Austin, TX",
                "qualification_status": "unknown",
                "updated_qualification_status": "qualified",
                "buying_intent": "high",
                "summary_markdown": "Controller and security review owner asking about SOC 2, role-based access, audit logs, retention, and DPA requirements."
            },
            {
                "organization_id": demo_org_id,
                "email": "sam.williams@forgeops-demo.com",
                "name": "Sam Williams",
                "business": "ForgeOps AI",
                "account_domain": "forgeops-demo.com",
                "total_sessions": 1,
                "first_seen_at": now - timedelta(days=8),
                "last_seen_at": now - timedelta(days=8),
                "total_time_spent_seconds": 740,
                "first_source": "Referral",
                "last_source": "Demo Chat",
                "last_location": "Chicago, IL",
                "qualification_status": "unqualified",
                "updated_qualification_status": "unqualified",
                "buying_intent": "low",
                "summary_markdown": "Lower-intent operations lead exploring whether finance automation is relevant before a near-term rollout is defined."
            }
        ]

        created_count = 0
        for person_data in people_data:
            result = await session.execute(
                select(PeopleProfile).where(
                    (PeopleProfile.organization_id == person_data["organization_id"]) &
                    (PeopleProfile.email == person_data["email"])
                )
            )
            existing_person = result.scalar_one_or_none()
            if not existing_person:
                result = await session.execute(
                    select(PeopleProfile).where(
                        (PeopleProfile.organization_id == person_data["organization_id"]) &
                        (PeopleProfile.name == person_data["name"])
                    )
                )
                existing_person = result.scalar_one_or_none()

            if existing_person:
                print(f"   ⚠️  Person {person_data['name']} already exists, updating")
                for key, value in person_data.items():
                    setattr(existing_person, key, value)
                self.test_data.setdefault('people_profiles', []).append(existing_person)
            else:
                person = PeopleProfile(**person_data)
                session.add(person)
                self.test_data.setdefault('people_profiles', []).append(person)
                created_count += 1

        await session.commit()
        print(f"✅ Created {created_count} people profiles")

    async def seed_account_data(self, session: AsyncSession):
        """Create account-level rollups for the Ramp demo Accounts section."""
        print("🏦 Creating account rollups...")

        demo_org_id = self.test_data['organizations'][3].id
        account_seed = {
            "lumora-demo.com": {
                "company_name": "Lumora AI",
                "summary_markdown": (
                    "Lumora AI is the hottest active account in the seeded Ramp workspace.\n\n"
                    "- Maya Chen is evaluating card rollout controls for a 180-person remote team.\n"
                    "- The account has clear NetSuite implementation needs and pricing questions.\n"
                    "- Recommended follow-up: pricing walkthrough plus spend policy workflow review."
                ),
            },
            "atlaslabs-demo.com": {
                "company_name": "Atlas Labs",
                "summary_markdown": (
                    "Atlas Labs is evaluating accounting automation during a QuickBooks-to-NetSuite migration.\n\n"
                    "- Ravi Patel needs confidence in GL mapping, reimbursements, receipt sync, and export reliability.\n"
                    "- The account is qualified but still needs technical implementation detail.\n"
                    "- Recommended follow-up: send the accounting integration checklist and review NetSuite cutover needs."
                ),
            },
            "cobaltbiotech-demo.com": {
                "company_name": "Cobalt Biotech",
                "summary_markdown": (
                    "Cobalt Biotech is a high-intent security and procurement review account.\n\n"
                    "- Elena Garcia asked about SOC 2, DPA, audit logs, role-based access, and retention.\n"
                    "- Security documentation is the main blocker before procurement can move forward.\n"
                    "- Recommended follow-up: route security packet and DPA details to the account team."
                ),
            },
            "forgeops-demo.com": {
                "company_name": "ForgeOps AI",
                "summary_markdown": (
                    "ForgeOps AI is a lower-intent exploratory account.\n\n"
                    "- Sam Williams has early curiosity but no urgent finance automation rollout.\n"
                    "- Keep the account warm, but prioritize higher-intent finance teams first."
                ),
            },
        }

        repo = AccountRepository(session)
        seeded_count = 0
        for account_domain, seed_data in account_seed.items():
            account = await repo.upsert_after_session(
                org_id=str(demo_org_id),
                account_domain=account_domain,
            )
            account.company_name = seed_data["company_name"]
            account.enrichment_status = "enriched"
            account.summary_markdown = seed_data["summary_markdown"]
            self.test_data.setdefault('accounts', []).append(account)
            seeded_count += 1

        await session.commit()
        print(f"✅ Created/updated {seeded_count} account rollups")

    async def seed_knowledge_gap_summaries(self, session: AsyncSession):
        """Create active demo knowledge gaps, run history, and evidence rows."""
        print("🧠 Creating knowledge gap summaries and evidence...")

        demo_org_id = self.test_data['organizations'][3].id
        now = datetime.now(timezone.utc)
        run = None
        run_result = await session.execute(
            select(KnowledgeGapAnalysisRun).where(
                (KnowledgeGapAnalysisRun.organization_id == demo_org_id) &
                (KnowledgeGapAnalysisRun.trigger_type == "seed_demo") &
                (KnowledgeGapAnalysisRun.source_type == "real_session")
            ).limit(1)
        )
        run = run_result.scalar_one_or_none()
        if not run:
            run = KnowledgeGapAnalysisRun(
                organization_id=demo_org_id,
                trigger_type="seed_demo",
                status="completed",
                source_type="real_session",
                trace_window_start=now - timedelta(days=14),
                trace_window_end=now - timedelta(hours=4),
                traces_fetched=12,
                traces_flagged=8,
                traces_analyzed=8,
                findings_created=7,
                consolidation_status="completed",
                summaries_created=3,
                processed_trace_ids=[
                    "demo-trace-ramp-pricing",
                    "demo-trace-ramp-accounting-integrations",
                    "demo-trace-ramp-security",
                ],
                started_at=now - timedelta(minutes=12),
                completed_at=now - timedelta(minutes=9),
                last_trace_created_at=now - timedelta(hours=4),
                extra_metadata={
                    "seeded": True,
                    "description": "Ramp-flavored demo evidence for the Daytona Hobbes workspace",
                },
            )
            session.add(run)
            await session.flush()

        gaps_data = [
            {
                "organization_id": demo_org_id,
                "run_id": run.id,
                "topic": "Pricing and packaging details",
                "category": "missing_knowledge",
                "summary": "Prospects ask which package supports cards, expense management, procurement, bill pay, and accounting implementation, but the assistant lacks a crisp pricing-packaging answer.",
                "occurrence_count": 6,
                "suggested_action": "Add a pricing-plan comparison note with spend volume, accounting stack, procurement scope, and handoff criteria.",
                "status": "active",
                "source_type": "real_session",
                "first_seen_at": now - timedelta(days=14),
                "last_seen_at": now - timedelta(hours=4, minutes=42),
                "resolution_type": "prompt_update",
                "resolution_type_confidence": 0.91,
                "findings": [
                    {
                        "trace_id": "demo-trace-ramp-pricing",
                        "trace_created_at": now - timedelta(hours=5),
                        "finding_data": {
                            "finding_type": "missing_knowledge",
                            "topic": "Pricing and packaging details",
                            "evidence": "The buyer asked which package supports card controls, NetSuite implementation, and procurement workflows, and the assistant could only offer a generic sales handoff.",
                            "details": "This appeared in a high-intent Ramp pricing evaluation and blocked a confident answer.",
                            "suggested_action": "Add approved Ramp packaging language and handoff rules.",
                        },
                    },
                    {
                        "trace_id": "demo-trace-ramp-pricing",
                        "trace_created_at": now - timedelta(hours=4, minutes=50),
                        "finding_data": {
                            "finding_type": "repeated_question",
                            "topic": "Pricing and packaging details",
                            "evidence": "Pricing and plan-boundary questions repeated after the card-control and NetSuite implementation explanation.",
                            "details": "The assistant needs a concise package comparison or an explicit escalation rule.",
                            "suggested_action": "Add a Ramp pricing comparison snippet for demo contexts.",
                        },
                    },
                ],
            },
            {
                "organization_id": demo_org_id,
                "run_id": run.id,
                "topic": "Accounting integration checklist",
                "category": "unanswered_question",
                "summary": "Buyers want a concrete QuickBooks-to-NetSuite transition checklist, including GL category mapping, reimbursement sync, receipt handling, and export reliability.",
                "occurrence_count": 4,
                "suggested_action": "Create an implementation checklist covering GL mapping, reimbursement ownership, receipt sync, and accounting export guardrails.",
                "status": "active",
                "source_type": "real_session",
                "first_seen_at": now - timedelta(days=9),
                "last_seen_at": now - timedelta(days=1, hours=1),
                "resolution_type": "prompt_update",
                "resolution_type_confidence": 0.86,
                "findings": [
                    {
                        "trace_id": "demo-trace-ramp-accounting-integrations",
                        "trace_created_at": now - timedelta(days=1, hours=2),
                        "finding_data": {
                            "finding_type": "unanswered_question",
                            "topic": "Accounting integration checklist",
                            "evidence": "The buyer asked for QuickBooks-to-NetSuite transition behavior, GL mapping, and reimbursement sync.",
                            "details": "The assistant gave a general integration answer but did not provide the concrete checklist requested.",
                            "suggested_action": "Publish an accounting integration checklist with GL mapping and export guidance.",
                        },
                    },
                    {
                        "trace_id": "demo-trace-ramp-accounting-integrations",
                        "trace_created_at": now - timedelta(days=1, hours=1, minutes=30),
                        "finding_data": {
                            "finding_type": "missing_knowledge",
                            "topic": "Accounting integration checklist",
                            "evidence": "The buyer requested the integration checklist as a prerequisite for technical approval.",
                            "details": "Checklist content is required for the next-step email and technical evaluation.",
                            "suggested_action": "Add checklist and owner routing to the sales agent knowledge base.",
                        },
                    },
                ],
            },
            {
                "organization_id": demo_org_id,
                "run_id": run.id,
                "topic": "Security packet and DPA process",
                "category": "segment_mismatch",
                "summary": "Security-conscious finance prospects ask for SOC 2, financial data retention, role-based access, audit logs, and DPA steps. The assistant answers generally but does not route procurement-ready requests clearly.",
                "occurrence_count": 3,
                "suggested_action": "Link the security FAQ, approved retention language, and procurement handoff owner in the demo prompt.",
                "status": "active",
                "source_type": "real_session",
                "first_seen_at": now - timedelta(days=6),
                "last_seen_at": now - timedelta(days=3, minutes=38),
                "resolution_type": "prompt_update",
                "resolution_type_confidence": 0.79,
                "findings": [
                    {
                        "trace_id": "demo-trace-ramp-security",
                        "trace_created_at": now - timedelta(days=3, hours=1),
                        "finding_data": {
                            "finding_type": "segment_mismatch",
                            "topic": "Security packet and DPA process",
                            "evidence": "A security evaluator asked for SOC 2, finance data retention, role-based access, audit logs, and DPA process details.",
                            "details": "The assistant answered at a high level but did not offer procurement-ready documents or escalation ownership.",
                            "suggested_action": "Add security packet links and DPA routing instructions.",
                        },
                    },
                    {
                        "trace_id": "demo-trace-ramp-security",
                        "trace_created_at": now - timedelta(days=3, minutes=50),
                        "finding_data": {
                            "finding_type": "user_dissatisfaction",
                            "topic": "Security packet and DPA process",
                            "evidence": "The buyer said procurement cannot approve without a DPA and retention details.",
                            "details": "This should trigger a legal/security handoff rather than a generic product answer.",
                            "suggested_action": "Route DPA requests to the account team and legal owner.",
                        },
                    },
                ],
            }
        ]

        created_count = 0
        created_finding_count = 0
        for gap_data in gaps_data:
            findings_data = gap_data.pop("findings")
            result = await session.execute(
                select(KnowledgeGapSummary).where(
                    (KnowledgeGapSummary.organization_id == gap_data["organization_id"]) &
                    (KnowledgeGapSummary.topic == gap_data["topic"]) &
                    (KnowledgeGapSummary.source_type == gap_data["source_type"]) &
                    (KnowledgeGapSummary.status == gap_data["status"])
                )
            )
            existing_gap = result.scalar_one_or_none()

            if existing_gap:
                print(f"   ⚠️  Knowledge gap {gap_data['topic']} already exists, skipping")
                gap = existing_gap
                if not gap.run_id:
                    gap.run_id = run.id
            else:
                gap = KnowledgeGapSummary(**gap_data)
                session.add(gap)
                await session.flush()
                created_count += 1

            raw_finding_ids = list(gap.raw_finding_ids or [])
            for finding_data in findings_data:
                existing_finding_result = await session.execute(
                    select(KnowledgeGapRawFinding).where(
                        (KnowledgeGapRawFinding.organization_id == demo_org_id) &
                        (KnowledgeGapRawFinding.run_id == run.id) &
                        (KnowledgeGapRawFinding.trace_id == finding_data["trace_id"])
                    )
                )
                matching_findings = existing_finding_result.scalars().all()
                finding = next(
                    (
                        item
                        for item in matching_findings
                        if (item.finding_data or {}).get("topic") == gap.topic
                        and (item.finding_data or {}).get("evidence") == finding_data["finding_data"]["evidence"]
                    ),
                    None,
                )
                if not finding:
                    finding = KnowledgeGapRawFinding(
                        organization_id=demo_org_id,
                        run_id=run.id,
                        trace_id=finding_data["trace_id"],
                        trace_created_at=finding_data["trace_created_at"],
                        finding_data=finding_data["finding_data"],
                        is_consolidated=True,
                    )
                    session.add(finding)
                    await session.flush()
                    created_finding_count += 1
                if str(finding.id) not in raw_finding_ids:
                    raw_finding_ids.append(str(finding.id))

            gap.raw_finding_ids = raw_finding_ids
            self.test_data.setdefault('knowledge_gap_summaries', []).append(gap)

        await session.commit()
        print(f"✅ Created {created_count} knowledge gap summaries and {created_finding_count} raw findings")

    async def seed_hyperspell_credentials(self, session: AsyncSession):
        """Create Hyperspell API credentials."""
        print("🔑 Creating Hyperspell credentials...")

        created_count = 0
        credential_orgs = [
            self.test_data['organizations'][0],
            self.test_data['organizations'][1],
            self.test_data['organizations'][3],
        ]
        for org in credential_orgs:
            # Check if credentials already exist for this organization
            result = await session.execute(
                select(HyperspellCredential).where(HyperspellCredential.organization_id == org.id)
            )
            existing_cred = result.scalar_one_or_none()

            if existing_cred:
                print(f"   ⚠️  Hyperspell credentials already exist for {org.name}, skipping")
            else:
                cred = HyperspellCredential(
                    organization_id=org.id,
                    user_token=f"test_hyperspell_token_{org.name.lower().replace(' ', '_')}",
                    token_expires_at=datetime.now(timezone.utc) + timedelta(days=365),
                    weights={"default": 1.0, "faq": 2.0}
                )
                session.add(cred)
                created_count += 1

        await session.commit()
        print(f"✅ Created {created_count} Hyperspell credentials")

    async def run_seed(self, clear_existing=False):
        """Run the complete seeding process."""
        try:
            await self.connect()
            await self.create_tables()

            async with self.session_factory() as session:
                # Clear existing data if requested
                if clear_existing:
                    await self.clear_existing_data(session)

                # Seed data in correct order
                await self.seed_users(session)
                await self.seed_organizations(session)
                await self.seed_organization_members(session)
                await self.seed_company_profiles(session)
                await self.seed_walkthroughs(session)
                await self.seed_demo_assets_and_mocks(session)
                await self.seed_session_data(session)
                await self.seed_sales_analytics(session)
                await self.seed_people_profiles(session)
                await self.seed_account_data(session)
                await self.seed_knowledge_gap_summaries(session)
                await self.seed_hyperspell_credentials(session)

                print("\n🎉 Database seeding completed successfully!")
                print("\n📊 Summary:")
                print(f"   - Users: {len(self.test_data.get('users', []))}")
                print(f"   - Organizations: {len(self.test_data.get('organizations', []))}")
                print(f"   - Walkthroughs: {len(self.test_data.get('walkthroughs', []))}")
                print(f"   - Knowledge Assets: {len(self.test_data.get('knowledge_assets', []))}")
                print(f"   - Session Recordings: {len(self.test_data.get('session_recordings', []))}")
                print(f"   - People Profiles: {len(self.test_data.get('people_profiles', []))}")
                print(f"   - Accounts: {len(self.test_data.get('accounts', []))}")
                print(f"   - Knowledge Gap Summaries: {len(self.test_data.get('knowledge_gap_summaries', []))}")

                print("\n🔐 Test Accounts:")
                for user in self.test_data.get('users', []):
                    print(f"   - {user.email} ({user.display_name})")

                print("\n🏢 Test Organizations:")
                for org in self.test_data.get('organizations', []):
                    print(f"   - {org.name}")

        except Exception as e:
            print(f"❌ Error during seeding: {e}")
            raise
        finally:
            if self.engine:
                await self.engine.dispose()

async def main():
    """Main entry point for the seeding script."""
    import sys

    print("🌱 Starting database seeding process...")
    print("=" * 50)

    # Check for --clear flag
    clear_existing = "--clear" in sys.argv
    if clear_existing:
        print("⚠️  WARNING: --clear flag detected. This will remove ALL existing data!")
        response = input("   Are you sure? (yes/no): ")
        if response.lower() != "yes":
            print("   Aborted.")
            return

    seeder = DatabaseSeeder()
    await seeder.run_seed(clear_existing=clear_existing)

    print("\n✨ You can now use the seeded data for local development!")
    print("   Run the backend with: cd backend && python -m uvicorn main:app --reload")

if __name__ == "__main__":
    asyncio.run(main())
