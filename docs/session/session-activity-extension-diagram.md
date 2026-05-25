# Session Activity Extension Sequence Diagram

This diagram shows how user sessions are automatically extended through activity and optionally through explicit extension requests.

## Key Features:
- Automatic activity tracking on every API call
- `last_activity` timestamp is updated on each request
- Optional explicit session extension endpoint
- Sessions remain valid as long as user is active

```mermaid
sequenceDiagram
    participant FE as Frontend
    participant API as Backend API
    participant Auth as AuthService
    participant Security as SecurityService
    participant Deps as Dependencies
    participant DB as Database
    
    Note over FE, DB: Session Extension Through Activity
    
    FE->>API: GET /api/auth/me<br/>Authorization: Bearer <valid_token>
    API->>Deps: get_current_user(credentials)
    Deps->>Auth: get_current_user(token)
    Auth->>Security: validate_session(token)
    
    Security->>Security: hash_token(token)
    Security->>DB: get_session_by_token(hashed_token)
    DB-->>Security: session_record {expires_at: future_timestamp, last_activity: old_timestamp}
    
    alt session.expires_at > now() (valid session)
        Security->>DB: update_last_activity(hashed_token)
        Note over DB: SET last_activity = NOW()<br/>WHERE session_token = hashed_token
        DB-->>Security: activity_updated
        Security-->>Auth: {session_id, user_id, created_at, last_activity, expires_at}
    else session expired
        Security->>DB: revoke_session(hashed_token)
        DB-->>Security: session_revoked
        Security-->>Auth: null
    end
    
    Auth-->>Deps: UserResponse(id, email, ...)
    Deps-->>API: current_user
    API-->>FE: HTTP 200 {user_data}
    
    Note over FE, DB: Optional: Explicit Session Extension
    
    rect rgb(60, 80, 60)
        Note over FE, DB: Frontend Requests Session Extension (Optional Endpoint)
        FE->>API: POST /api/auth/extend-session<br/>Authorization: Bearer <token>
        API->>Deps: get_current_user(credentials)
        Deps-->>API: current_user
        API->>Auth: extend_session(token, additional_hours)
        Auth->>Security: extend_session(token, additional_hours)
        
        Security->>Security: hash_token(token)
        Security->>DB: get_session_by_token(hashed_token)
        DB-->>Security: session_record
        
        alt session exists and valid
            Security->>Security: new_expiry = now() + additional_hours
            Security->>DB: update_session(session_id, {expires_at: new_expiry})
            DB-->>Security: session_updated
            Security-->>Auth: true (success)
        else session not found/invalid
            Security-->>Auth: false (failed)
        end
        
        Auth-->>API: success_boolean
        API-->>FE: HTTP 200 {"message": "Session extended successfully"}
    end
    
    Note over FE, DB: Automatic Activity-Based Extension Pattern
    
    rect rgb(60, 60, 80)
        loop Every API Request with Valid Token
            FE->>API: Any Protected Endpoint<br/>Authorization: Bearer <token>
            API->>Deps: get_current_user(credentials)
            Deps->>Auth: get_current_user(token)
            Auth->>Security: validate_session(token)
            Security->>DB: get_session_by_token(hashed_token)
            DB-->>Security: session_record
            
            alt session valid (not expired)
                Security->>DB: update_last_activity(hashed_token)
                Note over DB: Automatic activity timestamp update<br/>extends effective session life
                DB-->>Security: updated
                Security-->>Auth: session_info
                Auth-->>Deps: user_data
                Deps-->>API: current_user
                API-->>FE: HTTP 200 (successful request)
                Note over FE: Session stays alive through activity
            else session expired
                Security-->>Auth: null
                Auth-->>Deps: null
                Deps-->>API: HTTP 401
                API-->>FE: HTTP 401 (redirect to login)
            end
        end
    end
```

## Activity-Based Extension Logic

### Automatic Extension:
1. **Every API Call**: When `validate_session()` is called
2. **Activity Update**: `last_activity` timestamp is updated to current time
3. **Session Validity**: Session remains valid until `expires_at` timestamp
4. **No Extension**: The `expires_at` time itself is NOT extended automatically

### Manual Extension:
1. **Explicit Request**: Frontend can call session extension endpoint
2. **New Expiry**: `expires_at` is updated to `now() + additional_hours`
3. **Configurable Duration**: Can specify custom extension duration

## Configuration

- `SESSION_EXPIRY_HOURS`: Base session duration (default: 24 hours)
- Session extension can add additional hours to the expiry time

## Use Cases

### Automatic Activity Tracking:
- **Purpose**: Track when users are actively using the application
- **Benefit**: Security monitoring and analytics
- **Implementation**: Transparent to frontend

### Manual Session Extension:
- **Purpose**: Allow users to explicitly extend their session before it expires
- **Use Case**: Long-form work, important tasks
- **Implementation**: Frontend can show "extend session" prompts

## Database Schema

The `user_sessions` table tracks:
- `created_at`: When session was created
- `last_activity`: Last API call with this session (updated automatically)
- `expires_at`: When session will expire (can be extended manually)
- `is_active`: Whether session is still valid

## Frontend Implementation

```javascript
// Example: Check if session is close to expiring and offer extension
const sessionExpiresAt = new Date(sessionData.expires_at);
const now = new Date();
const minutesUntilExpiry = (sessionExpiresAt - now) / (1000 * 60);

if (minutesUntilExpiry < 30) { // 30 minutes warning
    showSessionExpiryWarning();
}
```