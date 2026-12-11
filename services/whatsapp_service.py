import requests

from config.logger import Logger
from config.settings import settings


class WhatsappService:
    def __init__(self):
        self.__base_url = settings.EVOLUTION_BASE_URL
        self.__headers = {
            'apikey': settings.EVOLUTION_API_KEY,
            'Content-Type': 'application/json',
        }
        self.__instance_name = settings.EVOLUTION_INSTANCE_NAME
        self.__logger = Logger(__name__)

    def send_message(self, recipient: str, text: str) -> dict:
        self.__logger.info(f'Sending WhatsApp notification to {recipient}')
        url = f'{self.__base_url}/message/sendText/{self.__instance_name}'
        payload = {
            'number': recipient,
            'text': text,
            'linkPreview': False,
        }
        self.__logger.debug(f'URL: {url}')
        self.__logger.debug(f'Payload: {payload}')

        response = requests.post(
            url,
            headers=self.__headers,
            json=payload,
            timeout=(5, 30),
        )
        response.raise_for_status()
        data = response.json()

        message_id = None
        status = None
        if isinstance(data, dict):
            key = data.get('key')
            if isinstance(key, dict):
                message_id = key.get('id')
            status = data.get('status')

        self.__logger.info(f'Notification accepted: id={message_id} status={status}')
        return data
