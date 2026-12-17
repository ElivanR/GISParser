import os
import time

from celery import Celery
from celery.exceptions import Reject
from sqlalchemy.exc import OperationalError

from .storage import database
from .worker import execute

app = Celery("gisparser", broker=os.environ["BROKER_URL"])
app.conf.update(
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    task_default_delivery_mode="persistent",
    worker_prefetch_multiplier=1,
    broker_transport_options={"confirm_publish": True},
    task_ignore_result=True,
)
db = database()


@app.task(bind=True)
def ingest(self, job, version):
    try:
        execute(
            db, job, version, self.request.hostname, os.environ["QUEUES"].split(",")
        )
    except OperationalError as error:
        # Если БД недоступна при захвате задания, сообщение должно вернуться в очередь.
        time.sleep(5)
        raise Reject(str(error), requeue=True) from error


def publish(job, version, queue):
    ingest.apply_async(args=(job, version), queue=queue)
