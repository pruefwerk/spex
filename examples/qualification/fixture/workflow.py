"""Start and complete the execution whose exact ID the test will observe."""

import asyncio

from temporalio import workflow
from temporalio.client import Client
from temporalio.worker import Worker


@workflow.defn(sandboxed=False)
class Reading:
    @workflow.run
    async def run(self) -> str:
        return "settled"


async def start(address, workflow_id):
    async with asyncio.timeout(90):
        client = await Client.connect(address)
        async with Worker(client, task_queue="spex", workflows=[Reading]):
            handle = await client.start_workflow(Reading.run, id=workflow_id, task_queue="spex")
            if await handle.result() != "settled" or not handle.first_execution_run_id:
                raise RuntimeError("Temporal did not return this workflow result and run")
            return handle.first_execution_run_id
