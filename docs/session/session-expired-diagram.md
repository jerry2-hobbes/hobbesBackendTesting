# Session Expired Sequence Diagram

This diagram shows what happens when a user's session expires and they need to re-authenticate.

## Key Features:
- Automatic session expiration detection on every API call
- Expired sessions are immediately revoked from database
- Frontend handles 401 responses by redirecting to login
- New login cleans up old sessions from same IP address

```mermaid
sequenceDiagram
    participant FE as Frontend
    participant API as Backend API
    participant Auth as AuthService
    participant Security as SecurityService
    participant Deps as Dependencies
    participant DB as Database
    
    Note over FE, DB: Session Expiration During API Request
    
    FE->>API: GET /api/auth/me<br/>Authorization: Bearer <expired_token>
    API->>Deps: get_current_user(credentials)
    Deps->>Auth: get_current_user(token)
    Auth->>Security: validate_session(token)
    
    Security->>Security: hash_token(token)
    Security->>DB: get_session_by_token(hashed_token)
    DB-->>Security: session_record {expires_at: past_timestamp, is_active: true}
    
    alt session.expires_at <= now()
        Security->>DB: revoke_session(hashed_token)
        DB-->>Security: session_revoked
        Security-->>Auth: null (session invalid)
    else session still valid
        Security->>DB: update_last_activity(hashed_token)
        DB-->>Security: updated
        Security-->>Auth: session_info
    end
    
    Auth-->>Deps: null (no user)
    Deps-->>API: HTTPException(401, "Could not validate credentials")
    API-->>FE: HTTP 401 {"detail": "Could not validate credentials"}
    
    Note over FE: Frontend detects 401, redirects to login
    
    rect rgb(60, 80, 60)
        Note over FE, DB: Frontend Handles Session Expiry
        FE->>FE: Clear stored tokens
        FE->>FE: Redirect to login page
        FE->>API: POST /api/auth/signin (re-authentication)
        API->>Auth: sign_in(email, password, ip, user_agent)
        
        Auth->>Security: create_session(user_id, new_token, ip, user_agent)
        Note over Security: Clean up existing sessions from same IP
        Security->>DB: revoke_user_sessions_by_ip(user_id, ip)
        DB-->>Security: revoked_count
        Security->>DB: create_session(user_id, hashed_token, expires_at, ip, user_agent)
        DB-->>Security: new_session
        Security-->>Auth: {session_id, expires_at, created_at}
        
        Auth-->>API: {user, access_token, session_id, session_expires_at}
        API-->>FE: HTTP 200 {user, access_token, ...}
        FE->>FE: Store new token, resume normal operation
    end
```

## Session Expiration Logic

1. **Validation Check**: Every protected API endpoint validates the session
2. **Expiry Comparison**: `session.expires_at <= datetime.utcnow()`
3. **Immediate Cleanup**: Expired sessions are revoked immediately
4. **User Experience**: Frontend receives 401 and handles re-authentication

## Configuration

- `SESSION_EXPIRY_HOURS`: How long sessions remain valid (default: 24 hours)

## Frontend Implementation Notes

The frontend should:
- Store tokens securely (e.g., httpOnly cookies or secure storage)
- Handle 401 responses globally with automatic redirect to login
- Clear stored tokens on logout or session expiry
- Optionally show session expiry warnings to users

## Database Cleanup

- Expired sessions are marked as `is_active = false` and `revoked_at = now()`
- Periodic cleanup jobs can delete old revoked sessions to keep the table size manageable