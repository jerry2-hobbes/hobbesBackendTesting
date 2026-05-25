# Database Architecture Diagrams

This document provides visual representations of the new database architecture to help understand the relationships and components.

## 🏗️ Class Diagram

```mermaid
classDiagram
    %% Abstract Base Classes
    class DatabaseInterface {
        <<abstract>>
        +connect() void
        +disconnect() void
        +health_check() bool
    }
    
    class RepositoryInterface~T~ {
        <<abstract>>
        +create(data: T) T
        +get_by_id(id: str) T
        +get_all(filters: Dict) List~T~
        +update(id: str, data: Dict) T
        +delete(id: str) bool
        +exists(id: str) bool
    }
    
    class QueryBuilder {
        <<abstract>>
        +where(field: str, operator: str, value: Any) QueryBuilder
        +limit(limit: int) QueryBuilder
        +order_by(field: str, direction: str) QueryBuilder
        +execute() List~Dict~
    }
    
    %% Database Implementations
    class FirebaseDatabase {
        -db: FirestoreClient
        -_initialized: bool
        +connect() void
        +disconnect() void
        +health_check() bool
        +get_collection(name: str) CollectionReference
        +get_document(collection: str, doc_id: str) DocumentReference
        +create_document(collection: str, data: Dict, doc_id: str) DocumentReference
        +get_document_data(collection: str, doc_id: str) Dict
        +update_document(collection: str, doc_id: str, data: Dict) DocumentReference
        +delete_document(collection: str, doc_id: str) bool
        +query_collection(collection: str, filters: List, limit: int) Query
    }
    
    class PostgresDatabase {
        -engine: AsyncEngine
        -session_factory: AsyncSessionMaker
        -_connection_string: str
        +connect() void
        +disconnect() void
        +health_check() bool
        +get_session() AsyncSession
    }
    
    %% Database Factory
    class DatabaseFactory {
        <<static>>
        +create_database(type: str) DatabaseInterface
        +get_current_database_type() str
        +is_postgres_enabled() bool
        +is_firebase_enabled() bool
    }
    
    %% Database Service
    class DatabaseService {
        -_database: DatabaseInterface
        -_database_type: str
        -_repositories: Dict
        +database: DatabaseInterface
        +database_type: str
        +connect() void
        +disconnect() void
        +health_check() bool
        +get_organization_by_client_key(key: str) Dict
        +get_agent_by_organization_id(org_id: str) Dict
        +get_walkthrough_by_id(id: str) Dict
        +update_walkthrough_status(id: str, status: str, context: Dict, error: str) bool
        +log_processing_error(type: str, message: str, stack_trace: str, context: Dict) void
    }
    
    %% SQLAlchemy Models
    class BaseModel {
        <<abstract>>
        +id: str
        +created_at: DateTime
        +updated_at: DateTime
        +to_dict() Dict
        +from_dict(data: Dict) BaseModel
    }
    
    class Organization {
        +name: str
        +client_key: str
        +settings: JSON
        +metadata: JSON
        +agents: List~Agent~
    }
    
    class Agent {
        +name: str
        +organization_id: str
        +current_prod_version_id: str
        +settings: JSON
        +metadata: JSON
        +organization: Organization
        +versions: List~Version~
    }
    
    class Version {
        +name: str
        +agent_id: str
        +config: JSON
        +display_id: str
        +status: str
        +metadata: JSON
        +agent: Agent
    }
    
    class Walkthrough {
        +title: str
        +description: str
        +status: str
        +video_url: str
        +context: JSON
        +error: str
        +metadata: JSON
    }
    
    class SessionRecording {
        +session_id: str
        +user_id: str
        +organization_id: str
        +recording_data: JSON
        +metadata: JSON
    }
    
    class UserKnowledgeSource {
        +name: str
        +organization_id: str
        +source_type: str
        +source_url: str
        +metadata: JSON
        +pages: List~Page~
    }
    
    class Page {
        +title: str
        +url: str
        +content: str
        +knowledge_source_id: str
        +metadata: JSON
        +knowledge_source: UserKnowledgeSource
    }
    
    class ProcessingError {
        +error_type: str
        +error_message: str
        +stack_trace: str
        +context: JSON
        +metadata: JSON
    }
    
    %% Repository Implementations
    class BaseRepository~T~ {
        -session: AsyncSession
        -model_class: Type~T~
        +create(data: T) T
        +get_by_id(id: str) T
        +get_all(filters: Dict) List~T~
        +update(id: str, data: Dict) T
        +delete(id: str) bool
        +exists(id: str) bool
        +find_one(filters: Dict) T
        +find_many(filters: Dict, limit: int) List~T~
    }
    
    class OrganizationRepository {
        +get_by_client_key(key: str) Organization
        +get_by_name(name: str) Organization
    }
    
    class AgentRepository {
        +get_by_organization_id(org_id: str) List~Agent~
        +get_by_organization_id_and_name(org_id: str, name: str) Agent
        +get_production_agent(org_id: str) Agent
    }
    
    class WalkthroughRepository {
        +get_by_status(status: str) List~Walkthrough~
        +get_pending_walkthroughs() List~Walkthrough~
        +get_processing_walkthroughs() List~Walkthrough~
        +get_completed_walkthroughs() List~Walkthrough~
        +get_failed_walkthroughs() List~Walkthrough~
        +update_status(id: str, status: str, context: Dict, error: str) Walkthrough
    }
    
    %% PostgreSQL Session Management
    class PostgresSession {
        <<static>>
        +get_postgres_db() PostgresDatabase
        +get_postgres_session() AsyncGenerator~AsyncSession~
        +init_postgres_db() PostgresDatabase
        +close_postgres_db() void
    }
    
    %% Relationships
    DatabaseInterface <|-- FirebaseDatabase
    DatabaseInterface <|-- PostgresDatabase
    
    RepositoryInterface~BaseModel~ <|-- BaseRepository~BaseModel~
    BaseRepository~Organization~ <|-- OrganizationRepository
    BaseRepository~Agent~ <|-- AgentRepository
    BaseRepository~Walkthrough~ <|-- WalkthroughRepository
    
    BaseModel <|-- Organization
    BaseModel <|-- Agent
    BaseModel <|-- Version
    BaseModel <|-- Walkthrough
    BaseModel <|-- SessionRecording
    BaseModel <|-- UserKnowledgeSource
    BaseModel <|-- Page
    BaseModel <|-- ProcessingError
    
    Organization "1" --> "*" Agent : has
    Agent "1" --> "*" Version : has  
    UserKnowledgeSource "1" --> "*" Page : has
    
    DatabaseFactory ..> DatabaseInterface : creates
    DatabaseService --> DatabaseInterface : uses
    DatabaseService --> OrganizationRepository : uses
    DatabaseService --> AgentRepository : uses
    DatabaseService --> WalkthroughRepository : uses
    
    PostgresSession --> PostgresDatabase : manages
    BaseRepository --> PostgresSession : uses
```

## 🔧 Component Diagram

```mermaid
graph TB
    %% Application Layer
    subgraph "Application Layer"
        A[FastAPI App]
        B[WebSocket Handlers]
        C[API Endpoints]
        D[Services]
    end
    
    %% Database Service Layer
    subgraph "Database Service Layer"
        DS[DatabaseService]
        DF[DatabaseFactory]
        DI[DatabaseInterface]
    end
    
    %% Repository Layer
    subgraph "Repository Layer"
        BR[BaseRepository]
        OR[OrganizationRepository]
        AR[AgentRepository]
        WR[WalkthroughRepository]
        VR[VersionRepository]
        SR[SessionRecordingRepository]
        KR[UserKnowledgeSourceRepository]
        PR[PageRepository]
        ER[ProcessingErrorRepository]
    end
    
    %% Database Implementations
    subgraph "Database Implementations"
        subgraph "Firebase Implementation"
            FD[FirebaseDatabase]
            FA[Firebase Admin SDK]
        end
        
        subgraph "PostgreSQL Implementation"
            PD[PostgresDatabase]
            SA[SQLAlchemy ORM]
            PG[PostgreSQL Driver]
        end
    end
    
    %% Models Layer
    subgraph "Data Models"
        BM[BaseModel]
        OM[Organization]
        AM[Agent]
        VM[Version]
        WM[Walkthrough]
        SM[SessionRecording]
        KM[UserKnowledgeSource]
        PM[Page]
        EM[ProcessingError]
    end
    
    %% External Systems
    subgraph "External Systems"
        FS[Firebase Firestore]
        SB[Supabase PostgreSQL]
    end
    
    %% Data Flow
    A --> DS
    B --> DS
    C --> DS
    D --> DS
    
    DS --> DF
    DF --> DI
    DI --> FD
    DI --> PD
    
    DS --> BR
    BR --> OR
    BR --> AR
    BR --> WR
    BR --> VR
    BR --> SR
    BR --> KR
    BR --> PR
    BR --> ER
    
    OR --> OM
    AR --> AM
    WR --> WM
    VR --> VM
    SR --> SM
    KR --> KM
    PR --> PM
    ER --> EM
    
    BR --> SA
    SA --> PG
    PG --> SB
    
    FD --> FA
    FA --> FS
    
    MM --> PD
    FM --> FD
    FM --> PD
    MM --> MT
    
    %% Styling
    classDef appLayer fill:#e1f5fe,stroke:#01579b,stroke-width:2px
    classDef serviceLayer fill:#f3e5f5,stroke:#4a148c,stroke-width:2px
    classDef repoLayer fill:#e8f5e8,stroke:#1b5e20,stroke-width:2px
    classDef dbLayer fill:#fff3e0,stroke:#e65100,stroke-width:2px
    classDef modelLayer fill:#fce4ec,stroke:#880e4f,stroke-width:2px
    classDef Layer fill:#f1f8e9,stroke:#33691e,stroke-width:2px
    classDef externalLayer fill:#fafafa,stroke:#424242,stroke-width:2px
    
    class A,B,C,D appLayer
    class DS,DF,DI serviceLayer
    class BR,OR,AR,WR,VR,SR,KR,PR,ER repoLayer
    class FD,FA,PD,SA,PG dbLayer
    class BM,OM,AM,VM,WM,SM,KM,PM,EM modelLayer
    class FS,SB externalLayer
```

## 🔄 Data Flow Diagram

```mermaid
sequenceDiagram
    participant App as FastAPI Application
    participant DS as DatabaseService
    participant DF as DatabaseFactory
    participant DB as Database (Firebase/PostgreSQL)
    participant Repo as Repository
    participant Model as SQLAlchemy Model
    
    Note over App,Model: Database Operation Flow
    
    App->>DS: Request data operation
    DS->>DF: Get database instance
    DF->>DS: Return database (Firebase/PostgreSQL)
    
    alt Using PostgreSQL
        DS->>Repo: Use repository pattern
        Repo->>Model: Execute SQLAlchemy query
        Model->>DB: Execute SQL
        DB->>Model: Return results
        Model->>Repo: Return model instances
        Repo->>DS: Return data
    else Using Firebase
        DS->>DB: Direct Firebase operation
        DB->>DS: Return Firestore data
    end
    
    DS->>App: Return unified data format
```

## 🎯 Key Architectural Patterns

### 1. **Factory Pattern**
- `DatabaseFactory` creates appropriate database instances
- Easy switching between Firebase and PostgreSQL
- Environment-based configuration

### 2. **Repository Pattern**
- Abstract data access layer
- Entity-specific repositories with custom methods
- Clean separation between business logic and data access

### 3. **Strategy Pattern**
- Different database implementations implement the same interface
- Runtime switching between strategies
- Consistent API regardless of implementation

### 4. **Dependency Injection**
- Database service injects appropriate repositories
- Easy testing and mocking
- Loose coupling between components

### 5. **Adapter Pattern**
- Firebase wrapper adapts Firestore to common interface
- PostgreSQL implementation adapts SQLAlchemy to common interface
- Unified API for both databases

## 🔍 Understanding the Diagrams

### **Class Diagram**
- Shows inheritance relationships (solid lines with triangles)
- Shows associations (solid lines)
- Shows dependencies (dotted lines)
- Generic types shown with `~T~` notation

### **Component Diagram**
- Shows system components and their relationships
- Data flow between layers
- External system integrations
- Color-coded by layer responsibility

### **Data Flow Diagram**
- Shows sequence of operations
- Alternative paths for different database types
- Clear separation of concerns

## 🚀 Benefits of This Architecture

1. **Flexibility**: Easy switching between databases
2. **Maintainability**: Clear separation of concerns
3. **Testability**: Easy to mock and test components
4. **Scalability**: PostgreSQL handles complex queries better
5. **Migration Safety**: Gradual migration with rollback capability
6. **Type Safety**: SQLAlchemy models with proper relationships
7. **Performance**: Better indexing and query optimization with PostgreSQL

This architecture provides a robust foundation for your database migration while maintaining backward compatibility and allowing for future enhancements. 