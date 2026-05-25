# Video Upload Guide

This guide documents the two methods for uploading videos to the Hobbes platform.

---

## Method 1: Automatic Upload (Simple, One-Step)

**Best for**: Small to medium videos (< 100MB), quick testing, simple integrations

**Pros**:
- Single API call does everything
- Simpler to implement
- No client-side upload logic needed

**Cons**:
- Slower for large files (data travels through backend)
- Limited by backend timeout and memory
- Not ideal for files > 100MB

### Example

```bash
curl -X POST http://localhost:8000/api/videos/upload \
  -F "organization_id=aaca0efd-d49a-4179-887e-89d2d7853096" \
  -F "file=@/path/to/video.mp4" \
  -F "title=My Product Demo" \
  -F "description=Overview of key features" \
  -F "segmentation_criteria=shot"
```

### Response

```json
{
  "video_id": "550e8400-e29b-41d4-a716-446655440000",
  "organization_id": "aaca0efd-d49a-4179-887e-89d2d7853096",
  "filename": "video.mp4",
  "storage_path": "product_videos/aaca0efd-d49a-4179-887e-89d2d7853096/1699999999_video.mp4",
  "storage_url": "https://...supabase.co/storage/v1/object/public/...",
  "file_size_bytes": 52428800,
  "status": "pending",
  "message": "Video uploaded successfully. CloudGlue ingestion started in background."
}
```

### What Happens

1. File uploaded to backend via multipart form
2. Backend uploads to Supabase Storage
3. Database record created with status "pending"
4. CloudGlue segmentation starts in background
5. Response returned immediately

**Status progression**: `pending` → `segmenting` → `adding_to_collection` → `ready`

---

## Method 2: Direct Upload with Signed URLs (Optimized, Three-Step)

**Best for**: Large videos (> 100MB), production use, no file size limits

**Pros**:
- 2-3x faster (client uploads directly to Supabase)
- No file size limits
- Backend doesn't handle file bytes
- More scalable

**Cons**:
- Requires three API calls
- Slightly more complex client logic

### Step 1: Request Upload URL

```bash
curl -X POST http://localhost:8000/api/videos/request-upload \
  -H "Content-Type: application/json" \
  -d '{
    "organization_id": "aaca0efd-d49a-4179-887e-89d2d7853096",
    "filename": "large_video.mp4",
    "title": "HubSpot CRM Walkthrough",
    "description": "Complete product demonstration"
  }'
```

**Response**:
```json
{
  "video_id": "ed813572-6af6-486f-9c42-3bc70d9fb362",
  "upload_url": "https://...supabase.co/storage/v1/object/upload/sign/...",
  "storage_path": "product_videos/aaca0efd-d49a-4179-887e-89d2d7853096/1699999999_large_video.mp4",
  "expires_in": 3600
}
```

### Step 2: Upload Directly to Supabase

```bash
# Use the upload_url from Step 1
curl -X PUT "<upload_url_from_step_1>" \
  -H "Content-Type: video/mp4" \
  --upload-file /path/to/large_video.mp4 \
  --progress-bar
```

**This step happens directly between your client and Supabase - no backend bottleneck!**

### Step 3: Confirm Upload & Start Processing

```bash
# Use the video_id from Step 1
curl -X POST http://localhost:8000/api/videos/confirm-upload/ed813572-6af6-486f-9c42-3bc70d9fb362 \
  -H "Content-Type: application/json" \
  -d '{
    "segmentation_criteria": "shot"
  }'
```

**Response**:
```json
{
  "message": "Video upload confirmed. CloudGlue ingestion started in background.",
  "video_id": "ed813572-6af6-486f-9c42-3bc70d9fb362",
  "status": "pending",
  "file_size": 524288000
}
```

### What Happens

**Step 1**: Backend creates pending DB record and generates signed URL (valid for 1 hour)

**Step 2**: Client uploads file directly to Supabase Storage (fast!)

**Step 3**: Backend verifies file exists, updates metadata, starts CloudGlue processing

**Status progression**: `pending` → `segmenting` → `adding_to_collection` → `ready`

---

## Checking Upload Status

Both methods use the same status endpoint:

```bash
curl http://localhost:8000/api/videos/status/ed813572-6af6-486f-9c42-3bc70d9fb362 | jq
```

**Response**:
```json
{
  "video_id": "ed813572-6af6-486f-9c42-3bc70d9fb362",
  "organization_id": "aaca0efd-d49a-4179-887e-89d2d7853096",
  "filename": "large_video.mp4",
  "status": "ready",
  "cloudglue_file_id": "file_abc123",
  "cloudglue_collection_id": "coll_xyz789",
  "error_message": null,
  "created_at": "2025-11-13T10:30:00",
  "updated_at": "2025-11-13T10:35:00"
}
```

### Status Values

- `pending`: Video uploaded, waiting for processing
- `segmenting`: CloudGlue is analyzing and segmenting the video
- `adding_to_collection`: Adding segments to searchable collection
- `ready`: Video processed and searchable by phone agent ✅
- `failed`: Processing failed (check `error_message`)

---

## Segmentation Options

Both upload methods support two segmentation strategies:

### Shot-Based (Default, Recommended)
```json
{
  "segmentation_criteria": "shot"
}
```
- Detects scene changes automatically
- Adaptive detector finds natural breakpoints
- Segments: 10-60 seconds each
- Best for product demos and walkthroughs

### Narrative-Based (Experimental)
```json
{
  "segmentation_criteria": "narrative"
}
```
- Uses AI to detect topical/narrative changes
- Uniform 45-second chunks
- Best for longer educational content

---

## Listing Organization Videos

```bash
curl http://localhost:8000/api/videos/organization/aaca0efd-d49a-4179-887e-89d2d7853096 | jq
```

**Optional status filter**:
```bash
curl "http://localhost:8000/api/videos/organization/aaca0efd-d49a-4179-887e-89d2d7853096?status=ready" | jq
```

---

## Deleting Videos

```bash
curl -X DELETE http://localhost:8000/api/videos/ed813572-6af6-486f-9c42-3bc70d9fb362
```

This deletes both the database record and the file from Supabase Storage.

---

## Quick Reference

| Feature | Method 1: /upload | Method 2: Signed URLs |
|---------|-------------------|----------------------|
| API Calls | 1 | 3 |
| Speed (500MB file) | ~5-10 minutes | ~2-3 minutes |
| File Size Limit | ~100MB recommended | None |
| Complexity | Simple | Moderate |
| Use Case | Small files, testing | Large files, production |
| Backend Load | High | Low |

---

## Environment Variables

Required for video upload functionality:

```bash
# CloudGlue API
CLOUDGLUE_API_KEY=your_cloudglue_api_key

# Supabase Storage
SUPABASE_URL=https://your-project.supabase.co
SUPABASE_SERVICE_KEY=your_service_key
SUPABASE_STORAGE_BUCKET=hobbes-storage
```

---

## Troubleshooting

### Upload fails with timeout
- **Method 1**: File too large, use Method 2 instead
- **Method 2**: Check Supabase Storage quota

### Status stuck at "segmenting"
- Normal for large videos (can take 5-10 minutes)
- Check logs: `docker logs <container_name> | grep VIDEO_UPLOAD`

### Status shows "failed"
- Check `error_message` in status response
- Common causes:
  - Invalid video format (must be mp4, mov, avi, or webm)
  - CloudGlue API key not configured
  - CloudGlue timeout (increased to 10min, but very large files may still timeout)

### File not found after Step 2
- Ensure Step 2 completed successfully (check response)
- Verify file exists in Supabase Storage dashboard
- Wait a few seconds before calling Step 3

---

## Integration Examples

### Python with requests

```python
import requests

# Method 2 - Three-step upload
org_id = "aaca0efd-d49a-4179-887e-89d2d7853096"
video_path = "/path/to/video.mp4"

# Step 1: Request URL
response = requests.post(
    "http://localhost:8000/api/videos/request-upload",
    json={
        "organization_id": org_id,
        "filename": "demo.mp4",
        "title": "Product Demo"
    }
)
data = response.json()
video_id = data["video_id"]
upload_url = data["upload_url"]

# Step 2: Upload file
with open(video_path, "rb") as f:
    requests.put(upload_url, data=f, headers={"Content-Type": "video/mp4"})

# Step 3: Confirm
requests.post(
    f"http://localhost:8000/api/videos/confirm-upload/{video_id}",
    json={"segmentation_criteria": "shot"}
)

print(f"Video uploaded! ID: {video_id}")
```

### JavaScript/TypeScript

```typescript
// Method 2 - Three-step upload
const orgId = "aaca0efd-d49a-4179-887e-89d2d7853096";
const videoFile = document.getElementById("videoInput").files[0];

// Step 1: Request URL
const step1 = await fetch("http://localhost:8000/api/videos/request-upload", {
  method: "POST",
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify({
    organization_id: orgId,
    filename: videoFile.name,
    title: "Product Demo"
  })
});
const { video_id, upload_url } = await step1.json();

// Step 2: Upload file
await fetch(upload_url, {
  method: "PUT",
  headers: { "Content-Type": "video/mp4" },
  body: videoFile
});

// Step 3: Confirm
await fetch(`http://localhost:8000/api/videos/confirm-upload/${video_id}`, {
  method: "POST",
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify({ segmentation_criteria: "shot" })
});

console.log(`Video uploaded! ID: ${video_id}`);
```
