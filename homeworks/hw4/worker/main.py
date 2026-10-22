import asyncio
import logging
import os

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

from schema import wait_for_db, ensure_schema
from importer import import_if_needed
from train import train_all
from inference import run_inference

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("worker")

pool = None
train_running = False


async def job_train():
    global train_running
    train_running = True
    try:
        log.info("Train start")
        await train_all(pool)
        log.info("Train done")
    except Exception:
        log.exception("Train failed")
    finally:
        train_running = False


async def job_inference():
    if train_running:
        log.info("Train ещё выполняется — Inference пропущен")
        return
    try:
        log.info("Inference start")
        await run_inference(pool)
        log.info("Inference done")
    except Exception:
        log.exception("Inference failed")


async def main():
    global pool
    dsn = os.environ["DATABASE_URL"]
    data_dir = os.environ.get("DATA_DIR", "/data")
    train_cron = os.environ.get("TRAIN_CRON", "*/5 * * * *")
    inf_cron = os.environ.get("INFERENCE_CRON", "*/1 * * * *")

    pool = await wait_for_db(dsn)
    await ensure_schema(pool)
    await import_if_needed(pool, data_dir)

    scheduler = AsyncIOScheduler(timezone="UTC")
    scheduler.add_job(
        job_train, CronTrigger.from_crontab(train_cron),
        id="train", max_instances=1, coalesce=True, misfire_grace_time=60,
    )
    scheduler.add_job(
        job_inference, CronTrigger.from_crontab(inf_cron),
        id="inference", max_instances=1, coalesce=True, misfire_grace_time=60,
    )
    scheduler.start()
    log.info("планировщик запущен: train='%s' inference='%s'", train_cron, inf_cron)

    await job_train()
    await job_inference()

    while True:
        await asyncio.sleep(3600)


if __name__ == "__main__":
    asyncio.run(main())