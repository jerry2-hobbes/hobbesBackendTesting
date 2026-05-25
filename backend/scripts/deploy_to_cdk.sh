#!/bin/bash

# Script to prepare Lambda packages and deploy via CDK
# Usage: ./deploy_to_cdk.sh [environment] [--skip-preparation]
# 
# Parameters:
#   environment: Deployment environment (default: dev)
#   --skip-preparation: Skip the lambda package preparation step
#
# Examples:
#   ./deploy_to_cdk.sh                      # Deploy dev with full preparation
#   ./deploy_to_cdk.sh prod                 # Deploy production with full preparation
#   ./deploy_to_cdk.sh --skip-preparation   # Deploy dev, skip preparation
#   ./deploy_to_cdk.sh prod --skip-preparation  # Deploy production, skip preparation

set -e

# Parse arguments
SKIP_PREPARATION=false
ENVIRONMENT="dev"

for arg in "$@"; do
    case $arg in
        --skip-preparation)
            SKIP_PREPARATION=true
            ;;
        -*)
            echo "Unknown option: $arg"
            exit 1
            ;;
        *)
            ENVIRONMENT="$arg"
            ;;
    esac
done

SCRIPT_EXECUTION_DIR="$(pwd)"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BACKEND_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
CDK_DIR="$(cd "$SCRIPT_EXECUTION_DIR" && cd ../../../HobbesServiceCDK 2>/dev/null && pwd || echo "$SCRIPT_EXECUTION_DIR/../HobbesServiceCDK")"

echo "🚀 Starting CDK deployment workflow"
echo "📁 Backend: $BACKEND_DIR"
echo "🏗️  CDK: $CDK_DIR"
echo "🌍 Environment: $ENVIRONMENT"

if [ "$SKIP_PREPARATION" = "true" ]; then
    echo "⏭️  Skipping lambda package preparation (--skip-preparation flag used)"
else
    echo "📋 Lambda package preparation: ENABLED"
fi

# Check if CDK directory exists
if [ ! -d "$CDK_DIR" ]; then
    echo "❌ Error: CDK directory not found at $CDK_DIR"
    echo "Please ensure SyraServiceCDK is at the expected location"
    exit 1
fi

# Step 1: Prepare Lambda packages (conditional)
if [ "$SKIP_PREPARATION" = "true" ]; then
    echo "⏭️  Step 1: Skipping Lambda package preparation..."
    # Verify lambda-packages directory exists when skipping
    if [ ! -d "$CDK_DIR/lambda-packages" ]; then
        echo "❌ Error: Lambda packages directory not found at $CDK_DIR/lambda-packages"
        echo "💡 Run without --skip-preparation to create the packages first"
        exit 1
    fi
    echo "✅ Using existing lambda packages in $CDK_DIR/lambda-packages"
else
    echo "📦 Step 1: Preparing Lambda packages..."
    "$SCRIPT_DIR/prepare_lambda_packages.sh" "$CDK_DIR/lambda-packages"
fi

# Step 2: Navigate to CDK directory
echo "🏗️  Step 2: Navigating to CDK directory..."
cd "$CDK_DIR"

# Step 3: Install CDK dependencies if needed
echo "📚 Step 3: Checking CDK dependencies..."
if [ ! -d "node_modules" ]; then
    echo "📦 Installing CDK dependencies..."
    npm install
else
    echo "✅ CDK dependencies already installed"
fi

# Step 4: Deploy CDK stack
echo "🚀 Step 4: Deploying CDK stack..."
if [ "$ENVIRONMENT" = "prod" ]; then
    echo "🔴 Deploying to PRODUCTION environment"
    read -p "Are you sure you want to deploy to production? (y/N) " -n 1 -r
    echo
    if [[ ! $REPLY =~ ^[Yy]$ ]]; then
        echo "❌ Deployment cancelled"
        exit 1
    fi
    npx cdk deploy "*backend*Stack" --require-approval never
else
    echo "🟡 Deploying to $ENVIRONMENT environment"
    npx cdk deploy "*backend*Stack" --require-approval never
fi

echo "✅ CDK deployment completed!"
echo ""
echo "📋 Deployment Summary:"
if [ "$SKIP_PREPARATION" = "true" ]; then
    echo "  📦 Lambda Preparation: SKIPPED (used existing packages)"
else
    echo "  📦 Lambda Preparation: COMPLETED"
fi
echo "  🏗️  CDK Deployment: COMPLETED"
echo "  🌍 Environment: $ENVIRONMENT"
echo "  🔐 All Lambda functions deployed successfully"