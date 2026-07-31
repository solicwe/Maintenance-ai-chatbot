class MaintenanceAIException(Exception):
    """Base exception for Maintenance AI system"""
    pass

class InvalidQueryError(MaintenanceAIException):
    """Raised when user query is invalid or empty"""
    pass

class ProcessingError(MaintenanceAIException):
    """Raised when document processing fails"""
    pass

class SearchError(MaintenanceAIException):
    """Raised when search operation fails"""
    pass
