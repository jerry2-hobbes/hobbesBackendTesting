"""
Video segmentation package — decoupled from voice_pipeline.

Contains all segmentation workflow steps, services, routers, and the
Step Functions state machine definition.  This package has no dependency
on pipecat / onnxruntime, keeping Lambda cold starts fast.
"""
