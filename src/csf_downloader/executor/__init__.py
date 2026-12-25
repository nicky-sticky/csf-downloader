from csf_downloader.core import config
from csf_downloader.executor.backends.celery import executor as celery_executor
from csf_downloader.executor.backends.local import executor as local_executor

executor = celery_executor if config.settings.use_celery else local_executor
