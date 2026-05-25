"""
Timezone utilities for handling organization-local time calculations.
"""

from datetime import datetime, timedelta
from typing import Optional, Tuple
import pytz
from pytz import timezone, UTC


class TimezoneUtils:
    """Utility class for timezone conversions and date bucket calculations."""

    @staticmethod
    def get_timezone(tz_string: Optional[str] = None) -> pytz.tzinfo.BaseTzInfo:
        """
        Get a timezone object from string, defaulting to UTC if invalid.

        Args:
            tz_string: IANA timezone string (e.g., 'America/New_York')

        Returns:
            Timezone object
        """
        if not tz_string:
            return UTC

        try:
            return timezone(tz_string)
        except pytz.exceptions.UnknownTimeZoneError:
            return UTC

    @staticmethod
    def convert_to_organization_timezone(
        dt: datetime,
        organization_timezone: Optional[str] = None
    ) -> datetime:
        """
        Convert a datetime to the organization's timezone.

        Args:
            dt: DateTime to convert (should be timezone-aware)
            organization_timezone: IANA timezone string

        Returns:
            DateTime in organization's timezone
        """
        if not dt.tzinfo:
            # Assume UTC if naive datetime
            dt = UTC.localize(dt)

        tz = TimezoneUtils.get_timezone(organization_timezone)
        return dt.astimezone(tz)

    @staticmethod
    def get_date_buckets(
        dt: datetime,
        organization_timezone: Optional[str] = None
    ) -> dict:
        """
        Calculate date buckets for a datetime in the organization's timezone.

        Args:
            dt: DateTime to process
            organization_timezone: IANA timezone string

        Returns:
            Dictionary with day, week_start, month, and quarter strings
        """
        # Convert to organization timezone
        local_dt = TimezoneUtils.convert_to_organization_timezone(dt, organization_timezone)

        # Day bucket (YYYY-MM-DD)
        day = local_dt.strftime("%Y-%m-%d")

        # Week start (Monday in tenant timezone)
        days_since_monday = local_dt.weekday()
        week_start_dt = local_dt - timedelta(days=days_since_monday)
        week_start = week_start_dt.strftime("%Y-%m-%d")

        # Month bucket (YYYY-MM)
        month = local_dt.strftime("%Y-%m")

        # Quarter bucket (YYYY-Q#)
        quarter_num = (local_dt.month - 1) // 3 + 1
        quarter = f"{local_dt.year}-Q{quarter_num}"

        return {
            "day": day,
            "week_start": week_start,
            "month": month,
            "quarter": quarter
        }

    @staticmethod
    def get_day_boundaries(
        date_str: str,
        organization_timezone: Optional[str] = None
    ) -> Tuple[datetime, datetime]:
        """
        Get the start and end of a day in UTC from an organization-local date string.

        Args:
            date_str: Date string in YYYY-MM-DD format
            organization_timezone: IANA timezone string

        Returns:
            Tuple of (start_datetime_utc, end_datetime_utc)
        """
        tz = TimezoneUtils.get_timezone(organization_timezone)

        # Parse the date string and localize to organization timezone
        year, month, day = map(int, date_str.split('-'))
        local_start = tz.localize(datetime(year, month, day, 0, 0, 0))
        local_end = tz.localize(datetime(year, month, day, 23, 59, 59, 999999))

        # Convert to UTC for database queries
        utc_start = local_start.astimezone(UTC)
        utc_end = local_end.astimezone(UTC)

        return utc_start, utc_end

    @staticmethod
    def get_week_boundaries(
        week_start_str: str,
        organization_timezone: Optional[str] = None
    ) -> Tuple[datetime, datetime]:
        """
        Get the start and end of a week in UTC from an organization-local week start string.

        Args:
            week_start_str: Week start date string in YYYY-MM-DD format (Monday)
            organization_timezone: IANA timezone string

        Returns:
            Tuple of (start_datetime_utc, end_datetime_utc)
        """
        tz = TimezoneUtils.get_timezone(organization_timezone)

        # Parse the date string and localize to organization timezone
        year, month, day = map(int, week_start_str.split('-'))
        local_start = tz.localize(datetime(year, month, day, 0, 0, 0))
        local_end = local_start + timedelta(days=6, hours=23, minutes=59, seconds=59, microseconds=999999)

        # Convert to UTC for database queries
        utc_start = local_start.astimezone(UTC)
        utc_end = local_end.astimezone(UTC)

        return utc_start, utc_end

    @staticmethod
    def get_month_boundaries(
        month_str: str,
        organization_timezone: Optional[str] = None
    ) -> Tuple[datetime, datetime]:
        """
        Get the start and end of a month in UTC from an organization-local month string.

        Args:
            month_str: Month string in YYYY-MM format
            organization_timezone: IANA timezone string

        Returns:
            Tuple of (start_datetime_utc, end_datetime_utc)
        """
        tz = TimezoneUtils.get_timezone(organization_timezone)

        # Parse the month string
        year, month = map(int, month_str.split('-'))
        local_start = tz.localize(datetime(year, month, 1, 0, 0, 0))

        # Calculate last day of month
        if month == 12:
            next_month = tz.localize(datetime(year + 1, 1, 1, 0, 0, 0))
        else:
            next_month = tz.localize(datetime(year, month + 1, 1, 0, 0, 0))
        local_end = next_month - timedelta(microseconds=1)

        # Convert to UTC for database queries
        utc_start = local_start.astimezone(UTC)
        utc_end = local_end.astimezone(UTC)

        return utc_start, utc_end