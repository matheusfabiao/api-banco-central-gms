from enum import StrEnum


class NotificationStatus(StrEnum):
    QUEUED = 'QUEUED'
    PENDING = 'PENDING'
    SERVER_ACK = 'SERVER_ACK'
    DELIVERED = 'DELIVERED'
    ERROR = 'ERROR'
    UNKNOWN = 'UNKNOWN'
