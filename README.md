# ComfyUI 图像工作台

在浏览器里批量上传图片并填写处理描述。Python 后端逐张将图片和描述交给 ComfyUI，保存输出，并提供单张下载和整批 ZIP 下载。React + JavaScript 前端每两秒更新一次任务记录。

## 在 Linux 上运行

准备 Python 3.11+、Node.js 22.12+、近期版本的 ComfyUI，以及与所选工作流匹配的模型。若工作台和 ComfyUI 在同一台机器上，先在已有的 ComfyUI 环境里启动服务，例如在 ComfyUI 目录运行：

```bash
python main.py --listen 127.0.0.1 --port 8188
```

然后回到本项目根目录。以下示例使用内置的 Stable Diffusion 1.5 图生图工作流。将 `COMFY_CHECKPOINT` 改为你在 ComfyUI 中实际安装的模型文件名：

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -r backend/requirements.txt

npm --prefix frontend ci
npm --prefix frontend run build

export COMFY_URL=http://127.0.0.1:8188
export COMFY_CHECKPOINT=v1-5-pruned-emaonly.safetensors
python -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
```

打开 http://127.0.0.1:8000。若你从另一台机器访问 Linux，可以在自己的电脑上运行 `ssh -N -L 8000:127.0.0.1:8000 用户名@Linux主机`，然后打开同一地址。工作台供单用户使用，所有访问者共享任务和图片。通过内网地址部署时，请在代理层加上访问控制。

前后端分开开发时，先启动 Python 服务，再运行 `npm --prefix frontend run dev`。Vite 会将 `/api` 请求代理到本机的 8000 端口。

## 接入你现有的 ComfyUI 工作流

在 ComfyUI 中先验证工作流可以处理单张图片，然后导出 **API 格式** JSON。使用导出的 JSON 节点 ID 和 `inputs` 字段名设置绑定。例如图片节点为 `12`，文本节点为 `6`，保存节点为 `21`：

```bash
export COMFY_WORKFLOW=/srv/comfy/workflows/edit-api.json
export COMFY_IMAGE_INPUT=12:image
export COMFY_PROMPT_INPUT=6:text
export COMFY_OUTPUT_NODES=21
python -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
```

| 配置 | 用途 |
| --- | --- |
| `COMFY_URL` | ComfyUI HTTP 地址，默认 `http://127.0.0.1:8188` |
| `COMFY_WORKFLOW` | API 格式工作流 JSON 路径，默认 `backend/workflow.json` |
| `COMFY_CHECKPOINT` | 内置工作流的模型文件名。自定义工作流使用其 JSON 中的模型设置 |
| `COMFY_IMAGE_INPUT` | 接收上传图片路径的 `节点ID:字段`，默认 `2:image` |
| `COMFY_PROMPT_INPUT` | 接收描述的 `节点ID:字段`，默认 `3:text` |
| `COMFY_SEED_INPUT` | 可选的随机种子字段。内置工作流默认 `7:seed`，自定义工作流默认保留 JSON 中的种子 |
| `COMFY_OUTPUT_NODES` | 可选的输出节点 ID，多个 ID 用逗号分隔。留空时下载历史记录中的所有图片输出 |
| `COMFY_JOB_TIMEOUT` | 每张图提交后等待 ComfyUI 的秒数，包含在 ComfyUI 内部的排队时间，默认 `1800` |
| `BATCH_DATA_DIR` | SQLite、原图和结果的存放目录，默认项目根目录下的 `data/` |

## 日常使用

1. 拖入或选择最多 20 张 PNG、JPG、WebP 图片。每张最多 20 MB 和 4000 万像素。
2. 填写批量描述。图片列表里的单张描述会覆盖该图片的批量描述。提交后可关闭页面，服务器继续处理。
3. 在「最近批次」或「任务记录」中展开批次，查看进度、错误和单张下载链接。ZIP 包含发起下载时已成功处理的图片。

工作台使用一个常驻处理进程，请保持 Uvicorn 单 worker。重启后，已排队的任务会继续，已记录 ComfyUI 任务 ID 的任务会重新查询结果。若在请求提交时中断且未收到任务 ID，先检查 ComfyUI 队列，再决定是否重传。

页面显示最近 30 批。原图和结果保留在 `BATCH_DATA_DIR`，ComfyUI 也会在自身目录保存上传文件及输出。请使用持久磁盘并按需管理磁盘空间。

接口参考见 [ComfyUI 服务端路由](https://docs.comfy.org/development/comfyui-server/comms_routes)。
