from sqlalchemy import create_engine, text

from config.logger import Logger
from config.settings import settings


class EvolutionStatusRepository:
    """Read-only access to the Evolution API message status tables."""

    # SERVER_ACK only means the server received the message; DELIVERY_ACK
    # and later confirmations prove actual delivery.
    __TERMINAL_STATUSES = {'DELIVERY_ACK', 'DELIVERED', 'READ', 'PLAYED'}

    def __init__(self, engine=None):
        self.__logger = Logger(__name__)
        if engine is not None:
            self.__engine = engine
            return

        url = settings.EVOLUTION_DATABASE_URL
        self.__engine = create_engine(url, pool_pre_ping=True) if url else None
        if self.__engine is None:
            self.__logger.warning(
                'EVOLUTION_DATABASE_URL is not configured; '
                'delivery reconciliation is disabled.'
            )

    def get_status(self, message_id: str) -> str | None:
        if self.__engine is None or not message_id:
            return None

        with self.__engine.connect() as connection:
            statuses = (
                connection
                .execute(
                    text(
                        'SELECT "status" FROM "MessageUpdate" '
                        'WHERE "keyId" = :message_id'
                    ),
                    {'message_id': message_id},
                )
                .scalars()
                .all()
            )

            if statuses:
                return self.__pick_best_status(statuses)

            message_exists = connection.execute(
                text(
                    'SELECT 1 FROM "Message" WHERE "key"->>\'id\' = :message_id LIMIT 1'
                ),
                {'message_id': message_id},
            ).scalar()
            if message_exists:
                return 'PENDING'
            return None

    def find_message_by_text(
        self,
        recipient: str,
        message: str,
        since_timestamp: int,
    ) -> str | None:
        """Find a message already accepted by Evolution after an uncertain POST."""
        if self.__engine is None:
            return None

        with self.__engine.connect() as connection:
            return connection.execute(
                text(
                    'SELECT "key"->>\'id\' AS message_id '
                    'FROM "Message" '
                    'WHERE "key"->>\'remoteJid\' = :recipient '
                    "AND CAST(\"key\"->>'fromMe' AS TEXT) IN ('true', '1') "
                    'AND "messageTimestamp" >= :since_timestamp '
                    'AND ('
                    '"message"->>\'conversation\' = :message '
                    "OR \"message\"->'extendedTextMessage'->>'text' = :message "
                    "OR \"message\"->'ephemeralMessage'->'message'"
                    "->>'conversation' = :message "
                    "OR \"message\"->'ephemeralMessage'->'message'"
                    "->'extendedTextMessage'->>'text' = :message"
                    ') '
                    'ORDER BY "messageTimestamp" DESC '
                    'LIMIT 1'
                ),
                {
                    'recipient': recipient,
                    'message': message,
                    'since_timestamp': since_timestamp,
                },
            ).scalar()

    def __pick_best_status(self, statuses: list[str]) -> str | None:
        normalized = [
            status.upper() for status in statuses if isinstance(status, str) and status
        ]
        if not normalized:
            return None
        if any(status in self.__TERMINAL_STATUSES for status in normalized):
            return 'DELIVERED'
        if 'ERROR' in normalized or 'FAILED' in normalized:
            return 'ERROR'
        if 'SERVER_ACK' in normalized:
            return 'SERVER_ACK'
        if 'PENDING' in normalized:
            return 'PENDING'
        return normalized[-1]
