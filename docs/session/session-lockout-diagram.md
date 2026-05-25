# Session Lockout Sequence Diagram

This diagram shows the flow when a user account gets locked due to too many failed login attempts.

## Key Features:
- Triggers after 5 failed attempts within 60 minutes
- Automatically cleans up expired lockouts before creating new ones
- Revokes all active sessions when account is locked
- Provides clear error messages with lockout expiration time

```mermaid
sequenceDiagram
    participant FE as Frontend
    participant API as Backend API
    participant Auth as AuthService
    participant Security as SecurityService
    participant DB as Database
    
    Note over FE, DB: Session Lockout After Failed Login Attempts
    
    FE->>API: POST /api/auth/signin (invalid credentials)
    API->>Auth: sign_in(email, password, ip, user_agent)
    Auth->>Security: record_login_attempt(email, false, ip, user_agent, "invalid_password")
    Security->>DB: Count failed attempts in last 60 mins
    DB-->>Security: failed_count (e.g., 5)
    
    alt failed_count >= max_failed_attempts (5)
        Security->>DB: cleanup_expired_lockouts_for_user(user_id)
        DB-->>Security: cleaned_count
        Security->>DB: get_active_lockout(user_id)
        DB-->>Security: null (no active lockout)
        Security->>DB: create_lockout(user_id, failed_count, duration_hours, ip)
        DB-->>Security: lockout_record
        Security->>DB: revoke_all_user_sessions(user_id)
        DB-->>Security: revoked_count
        Security-->>Auth: {account_locked: true, lockout_until: timestamp}
    else failed_count < max_failed_attempts
        Security-->>Auth: {account_locked: false}
    end
    
    Auth-->>API: ValueError("Account locked until 2024-01-01 15:30:00 UTC")
    API-->>FE: HTTP 401 {"detail": "Account locked until..."}
    
    Note over FE: User sees lockout message with timestamp
    
    rect rgb(60, 80, 60)
        Note over FE, DB: Subsequent Login Attempts During Lockout
        FE->>API: POST /api/auth/signin (any credentials)
        API->>Auth: sign_in(email, password, ip, user_agent)
        Auth->>Security: check_account_lockout(user_id)
        Security->>DB: get_active_lockout(user_id)
        DB-->>Security: lockout_record {locked_until: future_timestamp}
        Security-->>Auth: {locked: true, locked_until: timestamp}
        Auth-->>API: ValueError("Account is locked until...")
        API-->>FE: HTTP 401 {"detail": "Account is locked until..."}
    end
```

## Configuration

The lockout behavior is controlled by environment variables:

- `MAX_FAILED_ATTEMPTS`: Maximum failed attempts before lockout (default: 5)
- `LOCKOUT_DURATION_HOURS`: How long the account stays locked (default: 1 hour)  
- `FAILED_ATTEMPT_WINDOW_MINUTES`: Time window for counting failed attempts (default: 60 minutes)

## Database Tables Involved

- `login_attempts`: Records each login attempt with timestamp and result
- `account_lockouts`: Tracks active and expired lockouts
- `user_sessions`: All user sessions are revoked when account is locked