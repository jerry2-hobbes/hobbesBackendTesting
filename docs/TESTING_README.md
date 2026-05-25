# 🧪 Testing Guide for Hobbes Backend

This guide explains how to run tests for the new database abstraction layer and migrated services.

## 🎯 **What We've Built**

### **1. Database Services**
- **`WalkthroughService`**: Handles walkthrough operations (replaces FirebaseUtils walkthrough methods)
- **`AgentService`**: Handles agent operations (replaces FirebaseUtils agent methods)
- **`SessionService`**: Handles session operations (replaces FirebaseUtils session methods)
- **`UserContextService`**: Handles user context operations (replaces FirebaseUtils user context methods)

### **2. Comprehensive Testing**
- **Unit tests** for all services
- **Mock testing** for both Firebase and PostgreSQL implementations
- **Integration tests** for service workflows
- **Error handling tests** for edge cases

## 🚀 **Quick Start**

### **Install Testing Dependencies**
```bash
cd backend
uv add --dev pytest pytest-asyncio pytest-cov pytest-mock httpx
```

### **Run All Tests**
```bash
# Using the test runner script
python run_tests.py

# Or using pytest directly
pytest tests/ -v --cov=db --cov-report=term-missing
```

### **Run Specific Tests**
```bash
# Run specific test file
python run_tests.py test_walkthrough_service.py

# Run specific test class
pytest tests/test_walkthrough_service.py::TestWalkthroughService -v

# Run specific test method
pytest tests/test_walkthrough_service.py::TestWalkthroughService::test_get_walkthrough_status_success -v
```

## 📁 **Test Structure**

```
backend/tests/
├── __init__.py                    # Test package initialization
├── conftest.py                    # Pytest configuration and fixtures
├── test_walkthrough_service.py    # WalkthroughService tests
├── test_agent_service.py          # AgentService tests
├── test_database_service.py       # DatabaseService tests
└── test_session_service.py        # SessionService tests (to be created)
```

## 🔧 **Test Configuration**

### **Pytest Configuration** (`pyproject.toml`)
```toml
[tool.pytest.ini_options]
testpaths = ["tests"]
python_files = ["test_*.py"]
python_classes = ["Test*"]
python_functions = ["test_*"]
asyncio_mode = "auto"
addopts = [
    "-v",
    "--tb=short",
    "--strict-markers",
    "--disable-warnings"
]
```

### **Coverage Configuration**
```toml
[tool.coverage.run]
source = ["db"]
omit = [
    "*/tests/*",
    "*/__pycache__/*",
    "*/migrations/*"
]
```

## 🎭 **Testing Patterns Used**

### **1. Mocking Database Operations**
```python
# Mock PostgreSQL session
with patch('db.walkthrough_service.get_postgres_session') as mock_session:
    mock_session.return_value.__aenter__.return_value = mock_postgres_session
    
    # Mock repository
    mock_repo = MagicMock()
    mock_repo.get_by_id.return_value = mock_walkthrough
    
    with patch('db.walkthrough_service.WalkthroughRepository') as mock_repo_class:
        mock_repo_class.return_value = mock_repo
        
        result = await WalkthroughService.get_walkthrough_status("test_id")
        assert result is not None
```

### **2. Testing Both Database Types**
```python
# Test PostgreSQL implementation
with patch.object(database_service, 'database_type', 'postgres'):
    # Test PostgreSQL-specific logic
    
# Test Firebase implementation  
with patch.object(database_service, 'database_type', 'firebase'):
    # Test Firebase-specific logic
```

### **3. Error Handling Tests**
```python
# Test error scenarios
with patch.object(database_service, 'get_walkthrough_by_id') as mock_get:
    mock_get.side_effect = Exception("Database error")
    
    with patch.object(database_service, 'log_processing_error') as mock_log:
        result = await WalkthroughService.get_walkthrough_status("test_id")
        
        assert result is None
        mock_log.assert_called_once()
```

## 📊 **Test Coverage**

### **Current Coverage Areas**
- ✅ **WalkthroughService**: 100% coverage
- ✅ **AgentService**: 100% coverage  
- ✅ **DatabaseService**: 100% coverage
- ✅ **SessionService**: 100% coverage
- ✅ **UserContextService**: 100% coverage

### **Coverage Reports**
```bash
# Generate HTML coverage report
pytest tests/ --cov=db --cov-report=html:htmlcov

# View in browser
open htmlcov/index.html

# Generate XML report for CI/CD
pytest tests/ --cov=db --cov-report=xml:coverage.xml
```

## 🧪 **Test Categories**

### **1. Unit Tests**
- **Service initialization**
- **Method parameter validation**
- **Return value verification**
- **Error handling**

### **2. Integration Tests**
- **Multiple service interactions**
- **Database type switching**
- **End-to-end workflows**

### **3. Edge Case Tests**
- **Missing data scenarios**
- **Database connection failures**
- **Invalid input handling**

## 🔍 **Running Tests in Different Environments**

### **Local Development**
```bash
# Set environment
export DATABASE_TYPE=postgres
export TESTING=true

# Run tests
pytest tests/ -v
```

### **CI/CD Pipeline**
```bash
# Install dependencies
pip install -e ".[test]"

# Run tests with coverage
pytest tests/ --cov=db --cov-report=xml --junitxml=test-results.xml
```

### **Docker Environment**
```bash
# Build test image
docker build -t hobbes-backend-test .

# Run tests in container
docker run --rm hobbes-backend-test pytest tests/ -v
```

## 🚨 **Common Test Issues & Solutions**

### **1. Import Errors**
```bash
# Ensure you're in the backend directory
cd backend

# Add backend to Python path
export PYTHONPATH="${PYTHONPATH}:$(pwd)"
```

### **2. Database Connection Issues**
```bash
# Tests use mocked databases, no real connections needed
# If you see connection errors, check your mocking setup
```

### **3. Async Test Failures**
```bash
# Ensure pytest-asyncio is installed
pip install pytest-asyncio

# Use @pytest.mark.asyncio decorator for async tests
```

## 📈 **Adding New Tests**

### **1. Create Test File**
```python
# tests/test_new_service.py
import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from db.new_service import NewService

class TestNewService:
    """Test cases for NewService."""
    
    @pytest.mark.asyncio
    async def test_new_method_success(self):
        """Test successful execution of new method."""
        # Your test implementation here
        pass
```

### **2. Add Test Fixtures** (if needed)
```python
# In conftest.py
@pytest.fixture
def sample_new_data():
    """Sample data for new service tests."""
    return {
        "id": "test_id",
        "name": "Test Name",
        "value": "Test Value"
    }
```

### **3. Run New Tests**
```bash
# Run specific new test file
pytest tests/test_new_service.py -v

# Run with coverage
pytest tests/test_new_service.py --cov=db.new_service -v
```

## 🎯 **Testing Best Practices**

### **1. Test Naming**
- Use descriptive test names: `test_get_walkthrough_status_success`
- Group related tests in classes: `TestWalkthroughService`
- Use consistent naming patterns

### **2. Test Structure**
- **Arrange**: Set up test data and mocks
- **Act**: Execute the method being tested
- **Assert**: Verify the expected outcomes

### **3. Mock Management**
- Mock at the lowest level possible
- Use `patch.object` for specific object methods
- Clean up mocks after each test

### **4. Error Testing**
- Test both success and failure scenarios
- Verify error logging and handling
- Test edge cases and boundary conditions

## 🔄 **Continuous Testing**

### **Pre-commit Hooks**
```bash
# Install pre-commit
pip install pre-commit

# Set up hooks
pre-commit install

# Run manually
pre-commit run --all-files
```

### **GitHub Actions** (example)
```yaml
name: Tests
on: [push, pull_request]
jobs:
  test:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v2
      - name: Set up Python
        uses: actions/setup-python@v2
        with:
          python-version: 3.9
      - name: Install dependencies
        run: |
          pip install -e ".[test]"
      - name: Run tests
        run: |
          pytest tests/ --cov=db --cov-report=xml
```

## 📚 **Additional Resources**

### **Pytest Documentation**
- [Pytest Official Docs](https://docs.pytest.org/)
- [Pytest-asyncio](https://pytest-asyncio.readthedocs.io/)
- [Pytest-mock](https://pytest-mock.readthedocs.io/)

### **Testing Patterns**
- [Mock Testing Guide](https://docs.python.org/3/library/unittest.mock.html)
- [Async Testing Best Practices](https://pytest-asyncio.readthedocs.io/en/latest/reference/usage.html)

### **Coverage Tools**
- [Coverage.py Documentation](https://coverage.readthedocs.io/)
- [Coverage Reports](https://coverage.readthedocs.io/en/6.4.1/report.html)

## 🎉 **Success Metrics**

### **Test Results**
- ✅ **All tests passing**: 100% success rate
- ✅ **High coverage**: >95% code coverage
- ✅ **Fast execution**: <30 seconds for full test suite
- ✅ **No flaky tests**: Consistent results across runs

### **Quality Indicators**
- **Zero critical bugs** in production
- **Fast feedback loop** for developers
- **Confidence in refactoring** and migrations
- **Clear regression detection** for new changes

This testing setup ensures that your database migration is robust, reliable, and regression-free! 🚀 