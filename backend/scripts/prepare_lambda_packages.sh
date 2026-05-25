#!/bin/bash

# Script to prepare Lambda packages for CDK deployment
# Usage: ./prepare_lambda_packages.sh [output_directory]
# 
# Parameters:
#   output_directory: Where to create lambda packages (default: ./lambda-packages)
#
# CDK Directory Resolution:
#   Automatically resolves to ../HobbesServiceCDK/lambda-packages relative to execution directory
#
# Environment variables:
#   SKIP_HYPERSPELL: Set to 1 to skip hyperspell installation for testing
#   PIP_INDEX_URL: Set custom PyPI index URL if needed

set -e  # Exit on any error

OUTPUT_DIR=${1:-"./lambda-packages"}

# Resolve CDK_DIR based on the current working directory where script is executed
SCRIPT_EXECUTION_DIR="$(pwd)"
CDK_DIR="$(cd "$SCRIPT_EXECUTION_DIR" && cd ../../HobbesServiceCDK/lambda-packages 2>/dev/null && pwd || echo "$SCRIPT_EXECUTION_DIR/../../HobbesServiceCDK/lambda-packages")"
if [ ! -d "$(dirname "$CDK_DIR")" ]; then
    echo "⚠️  CDK parent directory not found, will use local directory instead"
    echo "📁 CDK path attempted: $CDK_DIR"
fi
BACKEND_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

echo "🚀 Preparing Lambda packages in: $OUTPUT_DIR"
echo "📁 Backend directory: $BACKEND_DIR"
echo "📦 CDK directory: $CDK_DIR"

# Verify backend directory exists
if [ ! -d "$BACKEND_DIR" ]; then
    echo "❌ Error: Backend directory not found: $BACKEND_DIR"
    exit 1
fi

# Clean and create output directories
echo "🧹 Cleaning existing packages..."
rm -rf "$OUTPUT_DIR"
mkdir -p "$OUTPUT_DIR/hyperspell-auth"
mkdir -p "$OUTPUT_DIR/web-crawler"
mkdir -p "$OUTPUT_DIR/support-email"
mkdir -p "$OUTPUT_DIR/walkthrough-status"
mkdir -p "$OUTPUT_DIR/sessions-cleanup"

# Function to copy files with error checking
copy_file() {
    local src=$1
    local dest=$2
    if [ ! -f "$src" ]; then
        echo "❌ Error: Source file not found: $src"
        exit 1
    fi
    cp "$src" "$dest"
    echo "✅ Copied: $(basename "$src") $src to $dest"
}

# Function to copy directories with error checking
copy_dir() {
    local src=$1
    local dest=$2
    if [ ! -d "$src" ]; then
        echo "❌ Error: Source directory not found: $src"
        exit 1
    fi
    cp -r "$src" "$dest"
    echo "✅ Copied directory: $(basename "$src")"
}

# Copy Hyperspell auth Lambda
echo "🔐 Preparing Hyperspell auth Lambda..."
copy_file "$BACKEND_DIR/lambda_handlers/hyperspell_auth_handler.py" "$OUTPUT_DIR/hyperspell-auth/lambda_function.py"
copy_file "$BACKEND_DIR/lambda_handlers/hyperspell_auth_requirements.txt" "$OUTPUT_DIR/hyperspell-auth/requirements.txt"

# Copy Web crawler Lambda
echo "🕷️ Preparing Web crawler Lambda..."
copy_file "$BACKEND_DIR/lambda_handlers/web_crawler_handler.py" "$OUTPUT_DIR/web-crawler/lambda_function.py"
copy_file "$BACKEND_DIR/lambda_handlers/web_crawler_requirements.txt" "$OUTPUT_DIR/web-crawler/requirements.txt"

# Copy Support email Lambda
echo "📧 Preparing Support email Lambda..."
copy_file "$BACKEND_DIR/lambda_handlers/support_email_handler.py" "$OUTPUT_DIR/support-email/lambda_function.py"
copy_file "$BACKEND_DIR/lambda_handlers/support_email_requirements.txt" "$OUTPUT_DIR/support-email/requirements.txt"

# Copy Walkthrough status Lambda
echo "📊 Preparing Walkthrough status Lambda..."
copy_file "$BACKEND_DIR/lambda_handlers/walkthrough_status_handler.py" "$OUTPUT_DIR/walkthrough-status/lambda_function.py"
copy_file "$BACKEND_DIR/lambda_handlers/walkthrough_status_requirements.txt" "$OUTPUT_DIR/walkthrough-status/requirements.txt"

# Copy Sessions cleanup Lambda
echo "📧 Preparing Sessions cleanup Lambda..."
copy_file "$BACKEND_DIR/lambda_handlers/sessions_cleanup_handler.py" "$OUTPUT_DIR/sessions-cleanup/lambda_function.py"
copy_file "$BACKEND_DIR/lambda_handlers/sessions_cleanup_requirements.txt" "$OUTPUT_DIR/sessions-cleanup/requirements.txt"


# Create __init__.py files for proper Python imports
echo "🐍 Creating __init__.py files..."
touch "$OUTPUT_DIR/hyperspell-auth/__init__.py"
touch "$OUTPUT_DIR/web-crawler/__init__.py"
touch "$OUTPUT_DIR/support-email/__init__.py"
touch "$OUTPUT_DIR/walkthrough-status/__init__.py"
touch "$OUTPUT_DIR/sessions-cleanup/__init__.py"

# Copy shared dependencies for new lambdas
echo "📁 Copying shared dependencies..."
copy_dir "$BACKEND_DIR/common" "$OUTPUT_DIR/support-email/common"
copy_dir "$BACKEND_DIR/email_support" "$OUTPUT_DIR/support-email/email_support"
copy_dir "$BACKEND_DIR/websocket" "$OUTPUT_DIR/support-email/websocket"
copy_dir "$BACKEND_DIR/common" "$OUTPUT_DIR/walkthrough-status/common"

copy_file "$BACKEND_DIR/lambda_handlers/supabase_utils.py" "$OUTPUT_DIR/hyperspell-auth/supabase_utils.py"
copy_file "$BACKEND_DIR/lambda_handlers/supabase_utils.py" "$OUTPUT_DIR/web-crawler/supabase_utils.py"
copy_file "$BACKEND_DIR/lambda_handlers/supabase_utils.py" "$OUTPUT_DIR/support-email/supabase_utils.py"
copy_file "$BACKEND_DIR/lambda_handlers/supabase_utils.py" "$OUTPUT_DIR/walkthrough-status/supabase_utils.py"
copy_file "$BACKEND_DIR/lambda_handlers/supabase_utils.py" "$OUTPUT_DIR/sessions-cleanup/supabase_utils.py"

# Function to check package availability
check_package_availability() {
    local package=$1
    local version=$2
    echo "🔍 Checking if $package$version is available..."
    if pip3 index versions "$package" >/dev/null 2>&1; then
        echo "✅ $package is available on PyPI"
        return 0
    else
        echo "⚠️  $package may not be available on PyPI or requires authentication"
        return 1
    fi
}

# Install dependencies for each Lambda
echo "📦 Installing Lambda dependencies..."

# Install Hyperspell auth dependencies
echo "🔐 Installing Hyperspell auth dependencies..."

# Check if we should skip hyperspell for testing
if [ "$SKIP_HYPERSPELL" = "1" ]; then
    echo "⚠️  Skipping hyperspell installation (SKIP_HYPERSPELL=1)"
    echo "📝 Creating minimal requirements.txt without hyperspell"
    cd "$OUTPUT_DIR/hyperspell-auth"
    grep -v "hyperspell" requirements.txt > requirements_temp.txt && mv requirements_temp.txt requirements.txt || echo "# Hyperspell skipped" > requirements.txt
else
    cd "$OUTPUT_DIR/hyperspell-auth"
fi
# Clean any existing packages first, but preserve the copied files
find . -name "*.py" -not -name "lambda_function.py" -not -name "supabase_utils.py" -delete || true
find . -name "*.so" -delete || true
find . -name "*.dist-info" -type d -exec rm -rf {} + 2>/dev/null || true
# Verify requirements.txt exists
if [ ! -f "requirements.txt" ]; then
    echo "❌ Error: requirements.txt not found in $OUTPUT_DIR/hyperspell-auth"
    ls -la
    exit 1
fi
# Install with verbose output for debugging
echo "📋 Requirements content:"
cat requirements.txt

# Check hyperspell availability specifically
check_package_availability "hyperspell" ">=0.23"

echo "🔍 Attempting to install dependencies..."
# Try multiple installation strategies for better compatibility
if pip3 install -r requirements.txt -t . --no-cache-dir --platform manylinux2014_x86_64 --only-binary=:all: --python-version 3.11 --implementation cp --upgrade --force-reinstall; then
    echo "✅ Platform-specific installation successful"
elif pip3 install -r requirements.txt -t . --no-cache-dir --upgrade --force-reinstall; then
    echo "✅ Standard installation successful"
elif pip3 install -r requirements.txt -t . --no-cache-dir --no-binary=:none: --upgrade --force-reinstall; then
    echo "✅ Source installation successful"
else
    echo "❌ Failed to install dependencies. Troubleshooting steps:"
    echo ""
    echo "🔍 Checking hyperspell availability:"
    pip3 index versions hyperspell 2>&1 || echo "hyperspell not found on PyPI"
    echo ""
    echo "💡 Possible solutions:"
    echo "  1. Check if hyperspell is available on PyPI: pip3 search hyperspell"
    echo "  2. If it's a private package, configure authentication:"
    echo "     - Add --index-url https://your-private-index.com/simple/"
    echo "     - Or set PIP_INDEX_URL environment variable"
    echo "  3. Check if the version constraint is correct (>=0.23)"
    echo "  4. Try installing without version constraint: pip3 install hyperspell"
    echo "  5. Check your Python version compatibility"
    echo ""
    echo "📝 Current pip configuration:"
    pip3 config list
    echo ""
    echo "🛑 Stopping execution. Please resolve the hyperspell dependency issue."
    exit 1
fi
cd - > /dev/null

# Install Web crawler dependencies
echo "🕷️ Installing Web crawler dependencies..."
cd "$OUTPUT_DIR/web-crawler"
# Clean any existing packages first, but preserve the copied files
find . -name "*.py" -not -name "lambda_function.py" -not -name "supabase_utils.py" -delete || true
find . -name "*.so" -delete || true
find . -name "*.dist-info" -type d -exec rm -rf {} + 2>/dev/null || true
# Verify requirements.txt exists
if [ ! -f "requirements.txt" ]; then
    echo "❌ Error: requirements.txt not found in $OUTPUT_DIR/web-crawler"
    ls -la
    exit 1
fi
# Install with verbose output for debugging
pip3 install -r requirements.txt -t . --no-cache-dir --platform manylinux2014_x86_64 --only-binary=:all: --python-version 3.11 --implementation cp --upgrade --force-reinstall
cd - > /dev/null

# Install Support email dependencies
echo "📧 Installing Support email dependencies..."
cd "$OUTPUT_DIR/support-email"
# Clean any existing packages first, but preserve the copied files
find . -name "*.py" -not -name "lambda_function.py" -not -name "supabase_utils.py" -not -path "./common/*" -not -path "./email_support/*" -not -path "./websocket/*" -delete || true
find . -name "*.so" -delete || true
find . -name "*.dist-info" -type d -exec rm -rf {} + 2>/dev/null || true
# Verify requirements.txt exists
if [ ! -f "requirements.txt" ]; then
    echo "❌ Error: requirements.txt not found in $OUTPUT_DIR/support-email"
    ls -la
    exit 1
fi
# Install with verbose output for debugging
pip3 install -r requirements.txt -t . --no-cache-dir --platform manylinux2014_x86_64 --only-binary=:all: --python-version 3.11 --implementation cp --upgrade --force-reinstall
cd - > /dev/null

# Install Walkthrough status dependencies
echo "📊 Installing Walkthrough status dependencies..."
cd "$OUTPUT_DIR/walkthrough-status"
# Clean any existing packages first, but preserve the copied files
find . -name "*.py" -not -name "lambda_function.py" -not -name "supabase_utils.py" -not -path "./common/*" -delete || true
find . -name "*.so" -delete || true
find . -name "*.dist-info" -type d -exec rm -rf {} + 2>/dev/null || true
# Verify requirements.txt exists
if [ ! -f "requirements.txt" ]; then
    echo "❌ Error: requirements.txt not found in $OUTPUT_DIR/walkthrough-status"
    ls -la
    exit 1
fi
# Install with verbose output for debugging
pip3 install -r requirements.txt -t . --no-cache-dir --platform manylinux2014_x86_64 --only-binary=:all: --python-version 3.11 --implementation cp --upgrade --force-reinstall
cd - > /dev/null

# Install Session cleanup dependencies
echo "📊 Installing Session cleanup dependencies..."
cd "$OUTPUT_DIR/sessions-cleanup"
# Clean any existing packages first, but preserve the copied files
find . -name "*.py" -not -name "lambda_function.py" -not -name "supabase_utils.py" -not -path "./common/*" -delete || true
find . -name "*.so" -delete || true
find . -name "*.dist-info" -type d -exec rm -rf {} + 2>/dev/null || true
# Verify requirements.txt exists
if [ ! -f "requirements.txt" ]; then
    echo "❌ Error: requirements.txt not found in $OUTPUT_DIR/sessions-cleanup"
    ls -la
    exit 1
fi
# Install with verbose output for debugging
pip3 install -r requirements.txt -t . --no-cache-dir --platform manylinux2014_x86_64 --only-binary=:all: --python-version 3.11 --implementation cp --upgrade --force-reinstall
cd - > /dev/null

# Clean up unnecessary files to reduce size (but keep .so files and metadata for pydantic)
echo "🧹 Cleaning up package files..."
find "$OUTPUT_DIR" -name "*.pyc" -delete
find "$OUTPUT_DIR" -name "__pycache__" -type d -exec rm -rf {} + 2>/dev/null || true
# DON'T delete *.dist-info - pydantic needs this for email-validator metadata!
find "$OUTPUT_DIR" -name "tests" -type d -exec rm -rf {} + 2>/dev/null || true
find "$OUTPUT_DIR" -name "test" -type d -exec rm -rf {} + 2>/dev/null || true
# DON'T delete .so files - they're needed for binary packages like pydantic_core
find "$OUTPUT_DIR" -name "*.egg-info" -type d -exec rm -rf {} + 2>/dev/null || true
find "$OUTPUT_DIR" -name "*.whl" -delete 2>/dev/null || true
find "$OUTPUT_DIR" -name "*.txt" -path "*/bin/*" -delete 2>/dev/null || true
find "$OUTPUT_DIR" -name "*.md" -delete 2>/dev/null || true
find "$OUTPUT_DIR" -name "*.rst" -delete 2>/dev/null || true
find "$OUTPUT_DIR" -name "*.cfg" -delete 2>/dev/null || true
find "$OUTPUT_DIR" -name "*.ini" -delete 2>/dev/null || true

# Remove specific heavy directories if they exist
rm -rf "$OUTPUT_DIR"/*/playwright* 2>/dev/null || true
rm -rf "$OUTPUT_DIR"/*/chromium* 2>/dev/null || true
rm -rf "$OUTPUT_DIR"/*/firefox* 2>/dev/null || true
rm -rf "$OUTPUT_DIR"/*/webkit* 2>/dev/null || true

# Create a summary file
echo "📄 Creating package summary..."
cat > "$OUTPUT_DIR/package-info.txt" << 'EOF'
Lambda Package Summary
Generated: $(date)
Backend Source: $BACKEND_DIR

Hyperspell Auth Lambda:
- Handler: lambda_function.lambda_handler
- Dependencies: 1 package
- Size: varies

Web Crawler Lambda:
- Handler: lambda_function.lambda_handler
- Dependencies: 1 package
- Size: varies

Support Email Lambda:
- Handler: lambda_function.lambda_handler
- Dependencies: FastAPI, Supabase, SendGrid
- Size: varies

Walkthrough Status Lambda:
- Handler: lambda_function.lambda_handler
- Dependencies: Supabase
- Size: varies

Session Cleanup Lambda:
- Handler: lambda_function.lambda_handler
- Dependencies: Supabase
- Size: varies

CDK Usage (from ../../SyraServiceCDK):
```typescript
// Hyperspell Auth Lambda
const hyperspellAuthLambda = new Function(this, 'HyperspellAuthLambda', {
  runtime: Runtime.PYTHON_3_9,
  handler: 'lambda_function.lambda_handler',
  code: Code.fromAsset('lambda-packages/hyperspell-auth'),
});

// Web Crawler Lambda
const webCrawlerLambda = new Function(this, 'WebCrawlerLambda', {
  runtime: Runtime.PYTHON_3_9,
  handler: 'lambda_function.lambda_handler',
  code: Code.fromAsset('lambda-packages/web-crawler'),
});

// Support Email Lambda
const supportEmailLambda = new Function(this, 'SupportEmailLambda', {
  runtime: Runtime.PYTHON_3_9,
  handler: 'lambda_function.lambda_handler',
  code: Code.fromAsset('lambda-packages/support-email'),
});

// Walkthrough Status Lambda
const walkthroughStatusLambda = new Function(this, 'WalkthroughStatusLambda', {
  runtime: Runtime.PYTHON_3_9,
  handler: 'lambda_function.lambda_handler',
  code: Code.fromAsset('lambda-packages/walkthrough-status'),
});

// Session Cleanup Lambda
const sessionCleanupLambda = new Function(this, 'SessionCleanupLambda', {
  runtime: Runtime.PYTHON_3_9,
  handler: 'lambda_function.lambda_handler',
  code: Code.fromAsset('lambda-packages/session-cleanup'),
});
```
EOF

echo "✅ Lambda packages prepared successfully!"
echo "🔐 Hyperspell Auth Lambda: $OUTPUT_DIR/hyperspell-auth/"
echo "🕷️ Web Crawler Lambda: $OUTPUT_DIR/web-crawler/"
echo "📧 Support Email Lambda: $OUTPUT_DIR/support-email/"
echo "📊 Walkthrough Status Lambda: $OUTPUT_DIR/walkthrough-status/"
echo "🧹 Sessions Cleanup Lambda: $OUTPUT_DIR/sessions-cleanup/"
echo "📄 Package info: $OUTPUT_DIR/package-info.txt"

# Copy to CDK directory if it exists
if [ -d "$(dirname "$CDK_DIR")" ]; then
    echo "🚀 Copying packages to CDK directory..."
    mkdir -p "$CDK_DIR"
    cp -r "$OUTPUT_DIR"/* "$CDK_DIR/"
    echo "✅ Packages copied to: $CDK_DIR"
else
    echo "⚠️  CDK directory not found: $CDK_DIR"
    echo "   Packages are available in: $OUTPUT_DIR"
fi

echo ""
echo "🎉 Ready for CDK deployment!"
