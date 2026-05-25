
import uuid

class UUIDUtils:
    
    @staticmethod
    def is_valid_uuid(uuid_string):
        """
        Checks if a given string is a valid UUID.

        Args:
            uuid_string (str): The string to validate.

        Returns:
            bool: True if the string is a valid UUID, False otherwise.
        """
        try:
            uuid.UUID(uuid_string)
            return True
        except ValueError:
            return False