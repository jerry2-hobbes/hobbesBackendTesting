# Session Management Overview

This document provides an overview of the session management system implemented in the Hobbes backend, including security features, configuration options, and architectural decisions.

## Architecture Components

### Core Services
- **AuthService** (`backend/auth/services.py`): Main authentication logic
- **SecurityService** (`backend/auth/security_service.py`): Session and security operations  
- **UserSessionRepository** (`backend/db/repositories/user_session_repository.py`): Database operations
- **Dependencies** (`backend/auth/dependencies.py`): FastAPI dependency injection

### Database Models
- **UserSession** (`backend/db/models/user_session.py`): Session tracking
- **LoginAttempt** (`backend/db/models/login_attempt.py`): Failed login tracking
- **AccountLockout** (`backend/db/models/login_attempt.py`): Account lockout management

## Session Management Scenarios

### 1. [Session Lockout](./session-lockout-diagram.md)
Account lockout after multiple failed login attempts.

**Key Features:**
- 5+ failed attempts within 60 minutes triggers lockout
- 1-hour lockout duration (configurable)
- All active sessions are revoked
- Automatic cleanup of expired lockouts

### 2. [Session Expiration](./session-expired-diagram.md)
Handling expired sessions during API requests.

**Key Features:**
- 24-hour session validity (configurable)
- Automatic expiration detection
- Immediate session revocation
- Frontend 401 handling

### 3. [Activity-Based Extension](./session-activity-extension-diagram.md)
Extending sessions through user activity.

**Key Features:**
- Automatic activity tracking
- Manual session extension capability
- Last activity timestamp updates
- Configurable extension duration

## Security Features

### Session Security
- **Token Hashing**: JWT tokens are hashed before database storage
- **IP-based Cleanup**: New logins revoke previous sessions from same IP
- **Automatic Expiration**: Expired sessions are immediately revoked
- **Session Isolation**: Each session is tracked independently

### Account Protection
- **Failed Attempt Tracking**: All login attempts are logged
- **Progressive Lockout**: Account lockout after repeated failures
- **IP Address Logging**: Track IP addresses for security analysis
- **Session Revocation**: Mass session revocation on security events

### Data Cleanup
- **Expired Session Cleanup**: Automatic cleanup of expired sessions
- **Old Data Removal**: Configurable retention periods
- **Lockout History**: Maintain audit trail of security events

## Configuration

### Environment Variables

```bash
# Session Management
SESSION_EXPIRY_HOURS=24              # Session validity duration
JWT_DURATION_MINUTES=1440            # JWT token expiration (24 hours)
JWT_SECRET_KEY=your-secret-key       # JWT signing secret

# Account Lockout
MAX_FAILED_ATTEMPTS=5                # Failed attempts before lockout
LOCKOUT_DURATION_HOURS=1             # Account lockout duration
FAILED_ATTEMPT_WINDOW_MINUTES=60     # Window for counting failed attempts

# Database
DATABASE_URL=postgresql://...        # PostgreSQL connection string
```

### Default Values
- **Session Duration**: 24 hours
- **Max Failed Attempts**: 5 attempts
- **Lockout Duration**: 1 hour
- **Failed Attempt Window**: 60 minutes

## API Endpoints

### Authentication
- `POST /api/auth/signin` - Email/password login
- `POST /api/auth/signup` - User registration
- `POST /api/auth/signin/google` - Google OAuth login
- `POST /api/auth/logout` - Single session logout
- `POST /api/auth/logout-all` - All sessions logout

### Session Management
- `GET /api/auth/me` - Get current user (validates session)
- `GET /api/auth/sessions` - List active sessions
- `POST /api/auth/refresh` - Refresh user data

### Security Monitoring
- `GET /api/auth/login-attempts` - View login attempt history
- `GET /api/auth/lockout-history` - View account lockout history

## Frontend Integration

### Token Storage
```javascript
// Recommended: httpOnly cookies for security
// Alternative: Secure storage with proper cleanup
localStorage.setItem('access_token', token);
```

### Session Validation
```javascript
// Check token expiration before API calls
const tokenExpiry = new Date(sessionData.expires_at);
const isExpired = tokenExpiry <= new Date();

if (isExpired) {
    redirectToLogin();
}
```

### Error Handling
```javascript
// Global 401 handler
axios.interceptors.response.use(
    response => response,
    error => {
        if (error.response?.status === 401) {
            clearTokens();
            redirectToLogin();
        }
        return Promise.reject(error);
    }
);
```

## Database Schema

### user_sessions
```sql
CREATE TABLE user_sessions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    session_token TEXT NOT NULL UNIQUE,  -- Hashed JWT token
    ip_address TEXT,
    user_agent TEXT,
    is_active BOOLEAN DEFAULT true,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    last_activity TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    expires_at TIMESTAMP WITH TIME ZONE NOT NULL,
    revoked_at TIMESTAMP WITH TIME ZONE
);
```

### login_attempts
```sql
CREATE TABLE login_attempts (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    email TEXT NOT NULL,
    user_id UUID REFERENCES users(id) ON DELETE CASCADE,
    ip_address TEXT,
    user_agent TEXT,
    success BOOLEAN NOT NULL,
    failure_reason TEXT,  -- e.g., "invalid_password", "account_locked"
    attempted_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
);
```

### account_lockouts
```sql
CREATE TABLE account_lockouts (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    failed_attempt_count INTEGER NOT NULL,
    lockout_reason TEXT DEFAULT 'too_many_failed_attempts',
    ip_address TEXT,
    is_active BOOLEAN DEFAULT true,
    locked_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    locked_until TIMESTAMP WITH TIME ZONE NOT NULL,
    unlocked_at TIMESTAMP WITH TIME ZONE
);
```

## Monitoring and Analytics

### Security Metrics
- Failed login attempt rates
- Account lockout frequency
- Session duration patterns
- Geographic access patterns (via IP)

### Performance Metrics
- Session validation latency
- Database query performance
- Token generation/validation speed

### Cleanup Jobs
- Expired session cleanup (daily)
- Old login attempt cleanup (weekly)
- Lockout history cleanup (monthly)

## Best Practices

### Security
1. **Never log sensitive data** (passwords, tokens)
2. **Use HTTPS** for all authentication endpoints
3. **Implement rate limiting** at the API gateway level
4. **Monitor suspicious patterns** in login attempts
5. **Regular security audits** of session management code

### Performance
1. **Database indexing** on frequently queried columns
2. **Connection pooling** for database operations
3. **Caching** for frequently accessed user data
4. **Batch operations** for cleanup tasks

### User Experience
1. **Clear error messages** for authentication failures
2. **Session expiry warnings** before automatic logout
3. **Remember me** functionality (longer sessions)
4. **Multiple device management** (session list view)

## Future Enhancements

### Planned Features
- **Device fingerprinting** for enhanced security
- **Geolocation-based alerts** for unusual access patterns
- **Session sharing prevention** across multiple devices
- **Advanced analytics dashboard** for security monitoring

### Security Improvements
- **Multi-factor authentication** integration
- **Risk-based authentication** (unusual access patterns)
- **Session encryption** for sensitive operations
- **Real-time security alerts** for administrators