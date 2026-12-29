import asyncio
import json
import os
import secrets
import time
from copy import deepcopy
from pathlib import Path

import httpx


def node_input(graph, binding):
    node, field = binding.split(":", 1)
    inputs = graph[node]["inputs"]
    if field not in inputs:
        raise KeyError(binding)
    return inputs, field


class Comfy:
    def __init__(self, client):
        self.client = client
        default_workflow = Path(__file__).with_name("workflow.json")
        path = Path(os.getenv("COMFY_WORKFLOW", default_workflow)).resolve()
        self.graph = json.loads(path.read_text())
        self.image_binding = os.getenv("COMFY_IMAGE_INPUT", "2:image")
        self.prompt_binding = os.getenv("COMFY_PROMPT_INPUT", "3:text")
        self.seed_binding = os.getenv("COMFY_SEED_INPUT", "7:seed" if path == default_workflow else "")
        self.output_nodes = set(os.getenv("COMFY_OUTPUT_NODES", "").replace(",", " ").split())
        self.timeout = int(os.getenv("COMFY_JOB_TIMEOUT", "1800"))
        for binding in (self.image_binding, self.prompt_binding, self.seed_binding):
            if binding:
                node_input(self.graph, binding)
        if self.output_nodes - self.graph.keys():
            raise ValueError("COMFY_OUTPUT_NODES 包含不存在的节点")
        checkpoint = os.getenv("COMFY_CHECKPOINT")
        if checkpoint and path == default_workflow:
            self.graph["1"]["inputs"]["ckpt_name"] = checkpoint

    async def request(self, method, route, **kwargs):
        response = await self.client.request(method, route, **kwargs)
        if response.is_error:
            if response.status_code == 400 and route == "/prompt":
                try:
                    payload = response.json()
                except ValueError:
                    payload = {}
                details = payload.get("node_errors") or payload.get("error") or response.text
                raise RuntimeError(f"ComfyUI 工作流验证失败：{str(details)[:900]}")
            response.raise_for_status()
        return response

    async def prepare(self, path, mime, description, job_id):
        with path.open("rb") as image:
            response = await self.request(
                "POST", "/upload/image",
                files={"image": (f"{job_id}{path.suffix}", image, mime)},
                data={"type": "input", "subfolder": "batch_studio"},
            )
        uploaded = response.json()
        image_name = "/".join(filter(None, [uploaded.get("subfolder"), uploaded["name"]]))
        graph = deepcopy(self.graph)
        for binding, value in (
            (self.image_binding, image_name),
            (self.prompt_binding, description),
            (self.seed_binding, secrets.randbits(48)),
        ):
            if binding:
                inputs, field = node_input(graph, binding)
                inputs[field] = value
        return graph

    async def submit(self, graph):
        response = await self.request("POST", "/prompt", json={"prompt": graph})
        return response.json()["prompt_id"]

    async def wait_for_images(self, prompt_id, started):
        while time.time() < started + self.timeout:
            try:
                response = await self.request("GET", f"/history/{prompt_id}")
                entry = response.json().get(prompt_id)
            except httpx.TransportError:
                await asyncio.sleep(2)
                continue
            if entry:
                status = entry.get("status", {})
                if status.get("status_str") == "error":
                    for kind, message in reversed(status.get("messages", [])):
                        if kind in ("execution_error", "execution_interrupted"):
                            detail = message.get("exception_message") or kind
                            raise RuntimeError(f"ComfyUI 执行失败：{detail}")
                    raise RuntimeError("ComfyUI 执行失败")
                images = [
                    image
                    for node, output in entry.get("outputs", {}).items()
                    if not self.output_nodes or node in self.output_nodes
                    for image in output.get("images", [])
                ]
                if images or status.get("completed") or not status:
                    if not images:
                        raise RuntimeError("工作流未产出图片，请检查保存图片节点和输出节点配置")
                    return images
            await asyncio.sleep(2)
        raise RuntimeError("等待 ComfyUI 超时，请检查其队列状态")
