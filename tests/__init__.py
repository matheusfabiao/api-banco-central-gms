import os

# These values are set before any application module is imported. The
# application reads its settings from the environment and from .env, and
# load_dotenv() does not override variables that already exist.
os.environ['APP_DATABASE_URL'] = 'sqlite+pysqlite:///:memory:'
os.environ['EVOLUTION_DATABASE_URL'] = 'sqlite+pysqlite:///:memory:'
os.environ['BCB_BASE_URL'] = 'http://bcb.test'
os.environ['CVM_BASE_URL'] = 'http://cvm.test'
os.environ['WHATSAPP_GROUP_URL'] = 'http://group.test'
os.environ['EVOLUTION_BASE_URL'] = 'http://evolution.test'
os.environ['EVOLUTION_API_KEY'] = 'test-api-key'
os.environ['EVOLUTION_INSTANCE_NAME'] = 'test-instance'
os.environ['EVOLUTION_GROUP_JID'] = '123456789@g.us'
os.environ['NOTIFICATION_MAX_ATTEMPTS'] = '3'
os.environ['NOTIFICATION_BATCH_SIZE'] = '5'
os.environ['NOTIFICATION_MAX_AGE_HOURS'] = '24'
