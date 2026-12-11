from http import HTTPStatus

import requests

from config.database import database
from config.logger import Logger
from config.settings import settings
from enums.notification_status import NotificationStatus
from models.normative import BcbNormative
from models.notification import Notification
from utils.normative_data_utils import (
    format_bcb_message,
    format_bcb_normative_data,
)
from utils.normative_list import NORMATIVE_LIST


class BcbService:
    def __init__(self):
        self.__base_url = settings.BCB_BASE_URL
        self.__headers = {'User-Agent': 'curl/7.81.0', 'Accept': '*/*'}
        self.__logger = Logger(__name__)

    def __get_normatives(self):
        self.__logger.info('Fetching BCB normatives...')
        response = requests.get(
            url=self.__base_url,
            headers=self.__headers,
            timeout=(5, 30),
        )

        if response.status_code != HTTPStatus.OK:
            raise Exception(f'Error: {response.status_code} - {response.text}')

        return response.json().get('Rows', [])

    def handle_data(self):
        data = self.__get_normatives()
        if not data:
            raise ValueError('No BCB normatives found')
        raw_normatives = []
        session_generator = database.get_session()
        session = next(session_generator)
        try:
            for normative in data:
                normative_id = normative.get('listItemId')
                normative_type = normative.get('TipodoNormativoOWSCHCS')
                query = session.get(BcbNormative, normative_id)
                self.__logger.debug(f'Query: {query}')
                if query or normative_type not in NORMATIVE_LIST:
                    continue
                raw_normatives.append(normative)
            normatives = format_bcb_normative_data(raw_normatives)
            self.__logger.info(f'Found {len(normatives)} new BCB normatives')
            for normative in normatives:
                new_normative = BcbNormative(**normative)
                self.__logger.debug(f'New BCB normative: {new_normative.title}')
                session.add(new_normative)
                session.add(
                    Notification(
                        bcb_normative_id=new_normative.id,
                        recipient=settings.EVOLUTION_GROUP_JID,
                        message=format_bcb_message(new_normative),
                        status=NotificationStatus.QUEUED,
                    )
                )
            session.commit()
        finally:
            session_generator.close()
        return normatives
