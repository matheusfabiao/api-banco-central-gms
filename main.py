from zoneinfo import ZoneInfo

from apscheduler.schedulers.blocking import BlockingScheduler

from config.logger import Logger
from services.bcb_service import BcbService
from services.cvm_service import CvmService
from services.notification_service import NotificationService

scheduler = BlockingScheduler(timezone=ZoneInfo('America/Sao_Paulo'))
bcb_service = BcbService()
cvm_service = CvmService()
notification_service = NotificationService()
logger = Logger(__name__)

scheduler.add_job(
    bcb_service.handle_data,
    trigger='cron',
    hour='6-21',
    minute='*/10',
    day_of_week='mon-fri',
    id='bcb_normatives',
    max_instances=1,
    coalesce=True,
)

scheduler.add_job(
    cvm_service.handle_data,
    trigger='cron',
    hour='6-21',
    minute='0',
    day_of_week='mon-fri',
    id='cvm_normatives',
    max_instances=1,
    coalesce=True,
)

scheduler.add_job(
    notification_service.dispatch,
    trigger='cron',
    minute='*',
    id='notification_dispatch',
    max_instances=1,
    coalesce=True,
)

scheduler.add_job(
    notification_service.reconcile,
    trigger='cron',
    minute='*',
    id='notification_reconciliation',
    max_instances=1,
    coalesce=True,
)

if __name__ == '__main__':
    try:
        logger.info('Starting scheduler...')
        scheduler.start()
    except (KeyboardInterrupt, SystemExit):  # fmt: skip
        logger.info('Stopping scheduler...')
        scheduler.shutdown()
        logger.info('Scheduler stopped.')
