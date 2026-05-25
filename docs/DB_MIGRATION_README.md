# Database Migration Guide: Firebase to PostgreSQL

This guide explains how to migrate your Hobbes backend from Firebase NoSQL to PostgreSQL in Supabase using the new database abstraction layer.

## 🏗️ Architecture Overview

The new database architecture provides a clean abstraction layer that allows you to:

1. **Gradually migrate** from Firebase to PostgreSQL
2. **Switch between databases** using environment variables
3. **Maintain backward compatibility** during migration
4. **Use modern SQL features** with PostgreSQL
5. **Scale better** with relational database capabilities

### Folder Structure

```
backend/db/
├── __init__.py                 # Database package exports
├── base.py                     # Abstract base classes
├── database_factory.py         # Factory for creating database instances
├── database_service.py         # Unified service interface
├── models/                     # SQLAlchemy models
│   ├── __init__.py
│   ├── base.py                 # Base model with common fields
│   ├── organization.py         # Organization entity
│   ├── agent.py               # Agent entity
│   ├── version.py             # Version entity
│   ├── walkthrough.py         # Walkthrough entity
│   ├── session_recording.py   # Session recording entity
│   ├── user_knowledge_source.py # Knowledge source entity
│   ├── page.py                # Page entity
│   └── processing_error.py    # Processing error entity
├── repositories/               # Repository pattern implementation
│   ├── __init__.py
│   ├── base_repository.py     # Base CRUD operations
│   ├── organization_repository.py
│   ├── agent_repository.py
│   ├── version_repository.py
│   ├── walkthrough_repository.py
│   ├── session_recording_repository.py
│   ├── user_knowledge_source_repository.py
│   ├── page_repository.py
│   └── processing_error_repository.py
├── firebase/                   # Firebase implementation
│   ├── __init__.py
│   └── firebase_database.py   # Firebase wrapper
└── postgres/                   # PostgreSQL implementation
    ├── __init__.py
    ├── postgres_database.py   # PostgreSQL connection
    └── postgres_session.py    # Session management

```

## 🚀 Migration Steps

### 1. Environment Setup

Create a `.env` file in your `backend/` directory:

```bash
# Database Configuration
DATABASE_TYPE=firebase  # Change to 'postgres' when ready to migrate

# Supabase PostgreSQL Configuration
SUPABASE_DB_HOST=your-project.supabase.co
SUPABASE_DB_PORT=5432
SUPABASE_DB_NAME=postgres
SUPABASE_DB_USER=postgres
SUPABASE_DB_PASSWORD=your-db-password

# Database Debug (optional)
DB_ECHO=false
```

### 2. Install Dependencies

The migration adds new dependencies to `pyproject.toml`:

```bash
# Install new dependencies
uv add sqlalchemy asyncpg alembic
```

### 3. Supabase Setup

1. Create a Supabase project at [supabase.com](https://supabase.com)
2. Get your database connection details from the project settings
3. Update your `.env` file with the connection details

### 4. Run Migration

This step is performed outside the backend (see [firebase-to-supabase-migration repository](https://github.com/getsyra/firebase-to-supabase-migration))

### 5. Update Application Code

Replace Firebase usage with the new database service:

```python
# Before (Firebase)
from common.firebase_utils import firebase_utils
result = firebase_utils.db.collection("walkthroughs").document(walkthrough_id).get()

# After (Database Service)
from db.database_service import database_service
result = await database_service.get_walkthrough_by_id(walkthrough_id)
```

## 🔄 Database Switching

The system automatically switches between Firebase and PostgreSQL based on the `DATABASE_TYPE` environment variable:

- `DATABASE_TYPE=firebase` → Uses Firebase
- `DATABASE_TYPE=postgres` → Uses PostgreSQL

This allows you to:
- Test PostgreSQL while keeping Firebase as backup
- Gradually migrate different parts of your application
- Rollback quickly if issues arise

## 📊 Data Models

### Key Changes from Firebase

| Firebase Collection | PostgreSQL Table | Key Changes |
|-------------------|------------------|-------------|
| `organizations` | `organizations` | Added `client_key` unique constraint |
| `agents` | `agents` | Added foreign key to organizations |
| `versions` | `versions` | Added foreign key to agents |
| `walkthroughs` | `walkthroughs` | Structured status field |
| `session_recordings` | `session_recordings` | Added proper indexing |
| `userKnowledgeSources` | `user_knowledge_sources` | Added foreign key relationships |
| `pages` | `pages` | Added foreign key to knowledge sources |

### Benefits of PostgreSQL

1. **ACID Compliance**: Better data integrity
2. **Relationships**: Proper foreign key constraints
3. **Indexing**: Better query performance
4. **Transactions**: Atomic operations
5. **SQL**: Standard query language
6. **Scalability**: Better for complex queries

## 🛠️ Development Workflow

### During Migration

1. **Keep both databases** running
2. **Test thoroughly** with PostgreSQL
3. **Monitor performance** and data integrity
4. **Update code gradually** to use new service

### After Migration

1. **Remove Firebase dependencies** from `pyproject.toml`
2. **Delete Firebase configuration** files
3. **Update deployment** scripts
4. **Monitor** PostgreSQL performance

## 🔍 Troubleshooting

### Common Issues

1. **Connection Errors**: Check Supabase credentials
2. **Migration Failures**: Verify Firebase data structure
3. **Performance Issues**: Check PostgreSQL indexes
4. **Data Mismatches**: Compare Firebase and PostgreSQL data

### Debug Mode

Enable SQL logging by setting `DB_ECHO=true` in your `.env` file.

## 📚 API Reference

### Database Service

```python
from db.database_service import database_service

# Organizations
org = await database_service.get_organization_by_client_key("client123")
org = await database_service.get_organization_by_id("org123")

# Agents
agent = await database_service.get_agent_by_organization_id("org123")
versions = await database_service.get_agent_versions("agent123")

# Walkthroughs
walkthrough = await database_service.get_walkthrough_by_id("walk123")
await database_service.update_walkthrough_status("walk123", "completed")

# Knowledge Sources
sources = await database_service.get_knowledge_sources_by_organization("org123")
pages = await database_service.get_pages_by_knowledge_source("ks123")

# Error Logging
await database_service.log_processing_error("ValidationError", "Invalid data")
```

### Repository Pattern

```python
from db.repositories import WalkthroughRepository
from db.postgres.postgres_session import get_postgres_session

async with get_postgres_session() as session:
    repo = WalkthroughRepository(session)
    walkthrough = await repo.get_by_id("walk123")
    await repo.update_status("walk123", "processing")
```

## 🎯 Next Steps

1. **Set up Supabase** project and get credentials
2. **Update environment** variables
3. **Run migration** script
4. **Test thoroughly** with PostgreSQL
5. **Update application code** gradually
6. **Monitor and optimize** performance
7. **Remove Firebase** dependencies

## 🤝 Support

If you encounter issues during migration:

1. Check the logs for detailed error messages
2. Verify your Supabase connection details
3. Ensure all dependencies are installed
4. Review the data structure compatibility

The migration system is designed to be safe and reversible, so you can always rollback to Firebase if needed. 