"""
Email service for sending session summaries via SendGrid.
"""

import os
from typing import Optional
from loguru import logger
from sendgrid import SendGridAPIClient
from sendgrid.helpers.mail import Mail, Email, To, Content


class EmailService:
    """Service for sending transactional emails via SendGrid."""

    # Email template configuration
    # TODO: When supporting multiple companies, move this to database or per-organization config
    EMAIL_CONFIG = {
        "template_id": "d-245481f13eb14459a072c4b00744ffd7",
        "logo_url": "http://cdn.mcauto-images-production.sendgrid.net/5f4e357bd863d999/559e4211-3403-41e2-81c0-7e061a6247dd/1232x376.png",
        "linkedin_url": "https://www.linkedin.com/company/hihobbes",
        "x_url": "https://x.com/hihobbes",
        "cta_text_with_calendar": "Book a Call",
        "default_cta_url": "https://hihobbes.com",
        "default_cta_text": "Visit Our Website",
    }

    def __init__(self, api_key: Optional[str] = None, from_email: Optional[str] = None):
        """
        Initialize email service.

        Args:
            api_key: SendGrid API key (defaults to SENDGRID_API_KEY env var)
            from_email: From email address (required - should come from agent's recap_email)
        """
        self.api_key = api_key or os.environ.get("SENDGRID_API_KEY")
        self.from_email = from_email

        if not self.api_key:
            logger.warning("SendGrid API key not configured - email sending disabled")
            self.client = None
        else:
            try:
                self.client = SendGridAPIClient(self.api_key)
                logger.info(f"SendGrid email service initialized (from: {self.from_email})")
            except Exception as e:
                logger.error(f"Failed to initialize SendGrid client: {e}")
                self.client = None

    async def send_session_summary(
        self,
        to_email: str,
        session_summary: str,
        company_name: str = "Hobbes",
        session_id: Optional[str] = None,
        calendar_link: Optional[str] = None,
        contact_email: Optional[str] = None,
        template_id: Optional[str] = None,
    ) -> bool:
        """
        Send session summary email to user using SendGrid dynamic template.

        Args:
            to_email: Recipient email address
            session_summary: Markdown or plain text summary with "What we covered:" and "Key takeaways:" sections
            company_name: Name of the company/product discussed
            session_id: Optional session identifier for tracking
            calendar_link: Optional calendar booking link for scheduling
            contact_email: Optional contact email for questions (defaults to team@hihobbes.com)
            template_id: SendGrid template ID (defaults to env var SENDGRID_TEMPLATE_ID)

        Returns:
            True if email was sent successfully, False otherwise
        """
        if not self.client:
            logger.warning(f"Cannot send email to {to_email} - SendGrid not configured")
            return False

        try:
            # Get template ID from parameter or config
            template_id = template_id or self.EMAIL_CONFIG["template_id"]

            # Default contact email
            contact = contact_email or "team@hihobbes.com"

            # Parse the session summary to extract structured sections
            parsed_data = self._parse_session_summary(session_summary)

            # Prepare dynamic template data matching the SendGrid template variables
            template_data = {
                "organization_name": company_name,
                "intro_message": parsed_data["intro_message"],
                "covered_items": parsed_data["covered_items"],
                "key_takeaways": parsed_data["key_takeaways"],
                "contact_email": contact,
                # Branding/social links
                "logo_url": self.EMAIL_CONFIG["logo_url"],
                "linkedin_url": self.EMAIL_CONFIG["linkedin_url"],
                "x_url": self.EMAIL_CONFIG["x_url"],
            }

            # Add CTA button if calendar link is provided
            if calendar_link:
                template_data["cta_url"] = calendar_link
                template_data["cta_text"] = self.EMAIL_CONFIG["cta_text_with_calendar"]
            else:
                # Provide default CTA
                template_data["cta_url"] = self.EMAIL_CONFIG["default_cta_url"]
                template_data["cta_text"] = self.EMAIL_CONFIG["default_cta_text"]

            # Create message with template
            message = Mail(
                from_email=Email(self.from_email, "Hobbes Team"),
                to_emails=To(to_email),
            )

            # Set the template ID and dynamic data
            message.template_id = template_id
            message.dynamic_template_data = template_data

            # Send email (Reply-To is configured in SendGrid settings)
            # Click tracking is enabled via SendGrid account settings
            logger.info(f"Sending session summary email to {to_email} (session: {session_id}, template: {template_id})")
            response = self.client.send(message)

            if response.status_code in [200, 201, 202]:
                logger.info(f"✓ Session summary email sent to {to_email} (status: {response.status_code})")
                return True
            else:
                logger.error(
                    f"Failed to send email to {to_email} (status: {response.status_code}, "
                    f"body: {response.body}, headers: {response.headers})"
                )
                return False

        except Exception as e:
            # Check if it's an authentication error
            error_msg = str(e)
            if "401" in error_msg or "Unauthorized" in error_msg:
                logger.error(
                    f"SendGrid authentication failed - please check SENDGRID_API_KEY environment variable. "
                    f"Error: {e}"
                )
            else:
                logger.error(f"Error sending session summary email to {to_email}: {e}")
            return False

    def _parse_session_summary(self, summary: str) -> dict:
        """
        Parse AI-generated session summary to extract structured sections.

        Expected format:
        Great chatting with you about [context]!

        **What we covered:**
        • Item 1
        • Item 2

        **Key takeaways:**
        • Takeaway 1
        • Takeaway 2

        Args:
            summary: Raw session summary text

        Returns:
            Dictionary with intro_message, covered_items, and key_takeaways
        """
        import re

        # Initialize return data
        parsed = {
            "intro_message": "",
            "covered_items": [],
            "key_takeaways": []
        }

        # Extract intro message (everything before "**What we covered:**")
        intro_match = re.search(r'^(.*?)(?:\*\*What we covered:?\*\*|$)', summary, re.DOTALL | re.IGNORECASE)
        if intro_match:
            intro = intro_match.group(1).strip()
            # Clean up the intro (remove extra newlines and markdown)
            intro = re.sub(r'\n+', ' ', intro).strip()
            intro = self._strip_markdown(intro)
            parsed["intro_message"] = intro if intro else "Thanks for exploring our platform!"

        # Extract "What we covered" items
        covered_match = re.search(
            r'\*\*What we covered:?\*\*\s*(.*?)(?:\*\*Key takeaways?:?\*\*|$)',
            summary,
            re.DOTALL | re.IGNORECASE
        )
        if covered_match:
            covered_text = covered_match.group(1)
            # Extract bullet points (• or - or *)
            items = re.findall(r'[•\-\*]\s*(.+)', covered_text)
            # Strip markdown formatting from each item
            parsed["covered_items"] = [self._strip_markdown(item.strip()) for item in items if item.strip()]

        # Extract "Key takeaways" items
        takeaways_match = re.search(
            r'\*\*Key takeaways?:?\*\*\s*(.*?)$',
            summary,
            re.DOTALL | re.IGNORECASE
        )
        if takeaways_match:
            takeaways_text = takeaways_match.group(1)
            # Extract bullet points
            items = re.findall(r'[•\-\*]\s*(.+)', takeaways_text)
            # Strip markdown formatting from each item
            parsed["key_takeaways"] = [self._strip_markdown(item.strip()) for item in items if item.strip()]

        # Fallback: if we couldn't parse sections, provide defaults
        if not parsed["intro_message"]:
            parsed["intro_message"] = "Thanks for exploring our platform!"

        if not parsed["covered_items"]:
            # Use the full summary as a single item
            parsed["covered_items"] = [self._strip_markdown(summary.strip())]

        if not parsed["key_takeaways"]:
            # Provide a generic takeaway
            parsed["key_takeaways"] = ["We're here to help you get the most out of our platform"]

        logger.debug(f"Parsed email summary: intro_len={len(parsed['intro_message'])}, covered={len(parsed['covered_items'])}, takeaways={len(parsed['key_takeaways'])}")

        return parsed

    def _strip_markdown(self, text: str) -> str:
        """
        Remove markdown formatting symbols from text.

        Converts:
        - **bold** -> bold
        - *italic* -> italic
        - __bold__ -> bold
        - _italic_ -> italic

        Args:
            text: Text with markdown formatting

        Returns:
            Plain text without markdown symbols
        """
        import re

        # Remove bold (**text** or __text__)
        text = re.sub(r'\*\*(.+?)\*\*', r'\1', text)
        text = re.sub(r'__(.+?)__', r'\1', text)

        # Remove italic (*text* or _text_)
        # Be careful not to match bullet point asterisks
        text = re.sub(r'(?<!\*)\*(?!\*)(.+?)\*(?!\*)', r'\1', text)
        text = re.sub(r'(?<!_)_(?!_)(.+?)_(?!_)', r'\1', text)

        return text
