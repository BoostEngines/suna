"""
Utility functions for handling image operations.
"""

import base64
import uuid
from datetime import datetime
from core.utils.logger import logger
from core.services.supabase import DBConnection

async def _ensure_bucket(client, bucket_name: str) -> None:
    """Create bucket if it does not exist (idempotent best-effort)."""
    try:
        buckets = await client.storage.list_buckets()
        if any(b.get("name") == bucket_name for b in buckets):
            return
        await client.storage.create_bucket(bucket_name, public=True)
        logger.info(f"Created Supabase bucket '{bucket_name}'")
    except Exception as e:
        # Don't fail hard on ensure; upload will still raise if bucket truly missing
        logger.warning(f"Could not ensure bucket '{bucket_name}': {e}")

async def upload_base64_image(base64_data: str, bucket_name: str = "image-uploads") -> str:
    """Upload a base64 encoded image to Supabase storage and return the URL.
    
    Args:
        base64_data (str): Base64 encoded image data (with or without data URL prefix)
        bucket_name (str): Name of the storage bucket to upload to
        
    Returns:
        str: Public URL of the uploaded image
    """
    try:
        # Remove data URL prefix if present
        if base64_data.startswith('data:'):
            base64_data = base64_data.split(',')[1]
        
        # Decode base64 data
        image_data = base64.b64decode(base64_data)
        
        # Generate unique filename
        timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
        unique_id = str(uuid.uuid4())[:8]
        filename = f"image_{timestamp}_{unique_id}.png"
        
        # Upload to Supabase storage
        db = DBConnection()
        client = await db.client
        await _ensure_bucket(client, bucket_name)

        try:
            await client.storage.from_(bucket_name).upload(
                filename,
                image_data,
                {"content-type": "image/png"}
            )
        except Exception as e:
            # Retry once after ensure in case bucket was missing
            if "Bucket not found" in str(e) or "404" in str(e):
                await _ensure_bucket(client, bucket_name)
                await client.storage.from_(bucket_name).upload(
                    filename,
                    image_data,
                    {"content-type": "image/png"}
                )
            else:
                raise
        
        # Get public URL
        public_url = await client.storage.from_(bucket_name).get_public_url(filename)
        
        logger.debug(f"Successfully uploaded image to {public_url}")
        return public_url
        
    except Exception as e:
        logger.error(f"Error uploading base64 image: {e}")
        raise RuntimeError(f"Failed to upload image: {str(e)}")

async def upload_image_bytes(image_bytes: bytes, content_type: str = "image/png", bucket_name: str = "agent-profile-images") -> str:
    try:
        timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
        unique_id = str(uuid.uuid4())[:8]
        ext = "png"
        if content_type == "image/jpeg" or content_type == "image/jpg":
            ext = "jpg"
        elif content_type == "image/webp":
            ext = "webp"
        elif content_type == "image/gif":
            ext = "gif"
        filename = f"agent_profile_{timestamp}_{unique_id}.{ext}"

        db = DBConnection()
        client = await db.client
        await client.storage.from_(bucket_name).upload(
            filename,
            image_bytes,
            {"content-type": content_type}
        )

        public_url = await client.storage.from_(bucket_name).get_public_url(filename)
        logger.debug(f"Successfully uploaded agent profile image to {public_url}")
        return public_url
    except Exception as e:
        logger.error(f"Error uploading image bytes: {e}")
        raise RuntimeError(f"Failed to upload image: {str(e)}") 
