import React, { useEffect, useRef, useState } from 'react';
import { createRoot } from 'react-dom/client';
import {
  ArrowDownToLine, ArrowRight, ChevronDown, CircleAlert, Clock3, CloudUpload,
  Images, Layers3, LayoutGrid, LoaderCircle, Plus, SlidersHorizontal, X,
} from 'lucide-react';
import './style.css';

const MAX_IMAGES = 20;
const MAX_SIZE = 20 * 1024 * 1024;
const MAX_TEXT = 4000;
const STATUS = { queued: '排队中', processing: '处理中', done: '已完成', failed: '失败' };

async function readResponse(response) {
  if (response.ok) return response.json();
  const data = await response.json().catch(() => ({}));
  throw new Error(typeof data.detail === 'string' ? data.detail : `请求失败（${response.status}）`);
}

function BatchCard({ batch }) {
  const finished = batch.jobs.filter((job) => job.status === 'done').length;
  const failed = batch.jobs.filter((job) => job.status === 'failed').length;
  const active = finished + failed < batch.jobs.length;
  const [open, setOpen] = useState(false);
  const time = new Intl.DateTimeFormat('zh-CN', {
    month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit',
  }).format(batch.created * 1000);
  return (
    <article className="batch">
      <div className="batch-head">
        <button className="batch-toggle" type="button" onClick={() => setOpen(!open)} aria-expanded={open}>
          <span className="batch-icon"><Layers3 size={17} /></span>
          <span><strong>{batch.jobs[0].name}{batch.jobs.length > 1 && ` 等 ${batch.jobs.length} 张`}</strong>
            <small>{time} · {finished}/{batch.jobs.length} 完成{failed ? ` · ${failed} 张失败` : ''}</small></span>
          <ChevronDown size={17} className={open ? 'rotated' : ''} />
        </button>
        <span className={`badge ${active ? 'processing' : failed ? 'failed' : 'done'}`}>
          {active ? '进行中' : failed ? (finished ? '部分失败' : '失败') : '已完成'}
        </span>
        {finished > 0 && <a className="outline-button" href={batch.download_url}><ArrowDownToLine size={16} /> 下载 ZIP</a>}
      </div>
      {open && <div className="job-list">
        {batch.jobs.map((job) => (
          <div className="job" key={job.id}>
            <div className="job-info"><strong>{job.name}</strong><p>{job.description}</p>
              {job.error && <p className="job-error">{job.error}</p>}</div>
            <div className="job-actions"><span className={`badge ${job.status}`}>{STATUS[job.status]}</span>
              {job.outputs.map((output, index) => (
                <a className="outline-button" href={output.url} key={output.url}><ArrowDownToLine size={15} />
                  {job.outputs.length > 1 ? `下载图片 ${index + 1}` : '下载图片'}</a>
              ))}
            </div>
          </div>
        ))}
      </div>}
    </article>
  );
}

function TaskList({ batches, full, onViewAll, loading, error }) {
  const visible = full ? batches : batches.slice(0, 3);
  return (
    <section className="tasks" aria-labelledby="task-title">
      <div className="section-heading">
        <div><h2 id="task-title">{full ? '任务记录' : '最近批次'}</h2><p>查看每张图片的处理状态，下载单张图片或整批结果。</p></div>
        {!full && batches.length > 0 && <button type="button" className="text-button" onClick={onViewAll}>查看全部 <ArrowRight size={16} /></button>}
      </div>
      {error && <p className="notice error" role="alert"><CircleAlert size={16} />{error}</p>}
      {visible.length ? <div className="batch-list">{visible.map((batch) => <BatchCard batch={batch} key={batch.id} />)}</div> :
        <div className="empty-state"><span className="empty-icon"><Layers3 size={23} /></span>
          <strong>{loading ? '正在读取任务' : error ? '暂时无法读取任务' : '暂无任务'}</strong>
          <p>{loading || error ? '工作台会自动刷新。' : '提交第一批图片后，处理进度会显示在这里。'}</p>
        </div>}
    </section>
  );
}

function App() {
  const [view, setView] = useState('workspace');
  const [items, setItems] = useState([]);
  const [description, setDescription] = useState('');
  const [batches, setBatches] = useState([]);
  const [connected, setConnected] = useState(null);
  const [loading, setLoading] = useState(true);
  const [taskError, setTaskError] = useState('');
  const [formError, setFormError] = useState('');
  const [feedback, setFeedback] = useState('');
  const [dragging, setDragging] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const input = useRef(null);
  const dragDepth = useRef(0);
  const refreshVersion = useRef(0);

  useEffect(() => {
    const controller = new AbortController();
    let timer;
    let nextHealthCheck = 0;
    async function poll() {
      const signal = controller.signal;
      const version = refreshVersion.current;
      const requests = [fetch('/api/batches', { signal }).then(readResponse)];
      const checkHealth = Date.now() >= nextHealthCheck;
      if (checkHealth) {
        nextHealthCheck = Date.now() + 10000;
        requests.push(fetch('/api/health', { signal }).then(readResponse));
      }
      const [batchResult, healthResult] = await Promise.allSettled(requests);
      if (signal.aborted) return;
      if (version === refreshVersion.current) {
        if (batchResult.status === 'fulfilled') {
          setBatches(batchResult.value);
          setTaskError('');
        } else {
          setTaskError('无法读取任务记录，请检查 Python 服务。');
        }
      }
      if (checkHealth) setConnected(healthResult.status === 'fulfilled' && healthResult.value.comfy_connected);
      setLoading(false);
      timer = setTimeout(poll, 2000);
    }
    poll();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, []);

  const countActive = batches.flatMap((batch) => batch.jobs).filter(
    (job) => job.status === 'processing' || job.status === 'queued',
  ).length;
  const missingDescription = items.some((item) => !(item.description.trim() || description.trim()));

  function addFiles(files) {
    if (submitting) return;
    const accepted = [];
    const notices = new Set();
    for (const file of files) {
      if (!/\.(png|jpe?g|webp)$/i.test(file.name)) {
        notices.add('仅支持 PNG、JPG 和 WebP。');
      } else if (file.size === 0 || file.size > MAX_SIZE) {
        notices.add('图片需大于 0 字节且不超过 20 MB。');
      } else if (items.length + accepted.length >= MAX_IMAGES) {
        notices.add('每批最多上传 20 张图片。');
      } else {
        accepted.push({ file, description: '', preview: URL.createObjectURL(file) });
      }
    }
    setItems([...items, ...accepted]);
    setFormError([...notices].join(' '));
    setFeedback('');
  }

  function removeItem(preview) {
    URL.revokeObjectURL(preview);
    setItems((current) => current.filter((item) => item.preview !== preview));
  }

  async function submit(event) {
    event.preventDefault();
    if (!items.length || missingDescription || submitting) return;
    const body = new FormData();
    items.forEach(({ file }) => body.append('files', file));
    body.set('descriptions', JSON.stringify(items.map((item) => item.description.trim() || description.trim())));
    setSubmitting(true);
    setFormError('');
    setFeedback('');
    try {
      const batch = await readResponse(await fetch('/api/batches', { method: 'POST', body }));
      refreshVersion.current += 1;
      setBatches((current) => [batch, ...current.filter(({ id }) => id !== batch.id)].slice(0, 30));
      items.forEach((item) => URL.revokeObjectURL(item.preview));
      setItems([]);
      setFeedback(`已提交 ${batch.jobs.length} 张图片，可在最近批次查看进度。`);
    } catch (error) {
      setFormError(error.message);
    } finally {
      setSubmitting(false);
    }
  }

  function changeView(next) {
    setView(next);
    window.scrollTo(0, 0);
  }

  return (
    <div className="shell">
      <aside className="sidebar">
        <button type="button" className="brand" onClick={() => changeView('workspace')}>
          <span className="brand-icon"><Layers3 size={22} strokeWidth={1.8} /></span>
          <span><strong>图像工作台</strong><small>COMFYUI STUDIO</small></span>
        </button>
        <nav aria-label="工作台导航">
          <button type="button" className={view === 'workspace' ? 'nav active' : 'nav'} onClick={() => changeView('workspace')} aria-current={view === 'workspace' ? 'page' : undefined}>
            <LayoutGrid size={18} /> 批量处理
          </button>
          <button type="button" className={view === 'history' ? 'nav active' : 'nav'} onClick={() => changeView('history')} aria-current={view === 'history' ? 'page' : undefined}>
            <Clock3 size={18} /> 任务记录{countActive > 0 && <span className="nav-count">{countActive}</span>}
          </button>
        </nav>
        <div className="sidebar-foot"><span className="indicator" /> 自托管工作台</div>
      </aside>

      <div className="main-column">
        <header className="top-bar">
          <span>工作台 <span className="breadcrumb-divider">/</span> <strong>{view === 'workspace' ? '批量处理' : '任务记录'}</strong></span>
          <span className={`connection ${connected === true ? 'online' : connected === false ? 'offline' : ''}`} role="status">
            <span className="indicator" />{connected === null ? '正在检查 ComfyUI' : connected ? 'ComfyUI 已连接' : 'ComfyUI 未连接'}
          </span>
        </header>
        <main>
          {view === 'workspace' && <>
            <div className="page-heading"><h1>批量处理图片</h1><p>上传图片并填写处理描述，交由 ComfyUI 依次处理。</p></div>
            <form onSubmit={submit}>
              <div className="form-grid">
                <section className="panel" aria-labelledby="upload-heading">
                  <div className="panel-head"><span className="panel-icon"><Images size={20} /></span>
                    <div><h2 id="upload-heading">上传图片</h2><p>选择本次需要处理的原图</p></div>
                    <span className="file-count">{items.length} / {MAX_IMAGES} 张</span>
                  </div>
                  <input className="sr-only" type="file" multiple tabIndex={-1} aria-label="选择图片文件" accept=".png,.jpg,.jpeg,.webp" ref={input}
                    onChange={(event) => { addFiles(event.target.files); event.target.value = ''; }} />
                  <div className={`drop-zone ${dragging ? 'dragging' : ''}`}
                    onDragEnter={(event) => { event.preventDefault(); dragDepth.current += 1; setDragging(true); }}
                    onDragOver={(event) => event.preventDefault()}
                    onDragLeave={(event) => { event.preventDefault(); dragDepth.current -= 1; if (dragDepth.current <= 0) setDragging(false); }}
                    onDrop={(event) => { event.preventDefault(); dragDepth.current = 0; setDragging(false); addFiles(event.dataTransfer.files); }}>
                    <span className="upload-icon"><CloudUpload size={27} strokeWidth={1.65} /></span>
                    <strong>将图片拖到这里</strong>
                    <p>支持 PNG、JPG、WebP，单张最大 20 MB</p>
                    <button type="button" className="outline-button choose" disabled={submitting || items.length >= MAX_IMAGES} onClick={() => input.current.click()}>
                      <Plus size={16} /> 选择图片
                    </button>
                  </div>
                  {items.length > 0 && <div className="selected-list">
                    {items.map((item) => (
                      <div className="selected-item" key={item.preview}>
                        <img src={item.preview} alt="" />
                        <div className="selected-fields">
                          <strong title={item.file.name}>{item.file.name}</strong>
                          <input aria-label={`${item.file.name} 的单张描述`} maxLength={MAX_TEXT} value={item.description}
                            placeholder="单张描述（可选）" disabled={submitting}
                            onChange={(event) => {
                              const value = event.target.value;
                              setItems((current) => current.map((entry) => entry === item ? { ...entry, description: value } : entry));
                            }} />
                        </div>
                        <button type="button" className="icon-button" aria-label={`移除 ${item.file.name}`} disabled={submitting} onClick={() => removeItem(item.preview)}><X size={18} /></button>
                      </div>
                    ))}
                  </div>}
                </section>

                <section className="panel" aria-labelledby="description-heading">
                  <div className="panel-head"><span className="panel-icon"><SlidersHorizontal size={19} /></span>
                    <div><h2 id="description-heading">处理描述</h2><p>告诉 ComfyUI 你希望如何修改这些图片</p></div>
                  </div>
                  <label htmlFor="description" className="field-label">批量默认描述</label>
                  <div className="textarea-wrap">
                    <textarea id="description" maxLength={MAX_TEXT} value={description} disabled={submitting}
                      onChange={(event) => { setDescription(event.target.value); setFeedback(''); }}
                      placeholder="例如：保留原图构图，改为柔和自然光，使用暖色调和细腻的胶片质感。" />
                    <span className="character-count">{description.length} / {MAX_TEXT}</span>
                  </div>
                  <p className="field-help">为某张图片填写单张描述后，将优先使用该描述。</p>
                </section>
              </div>
              <div className="submit-bar">
                <div className="submit-copy">
                  {formError ? <p role="alert" className="notice error"><CircleAlert size={16} /> {formError}</p> :
                    feedback ? <p role="status" className="notice success">{feedback}</p> :
                    <p>{!items.length ? '添加图片后即可填写描述并提交。' : missingDescription ? '请填写默认描述，或为每张图片填写描述。' : `已准备 ${items.length} 张图片。`}</p>}
                </div>
                <button type="submit" className="primary-button" disabled={!items.length || missingDescription || submitting}>
                  {submitting ? <><LoaderCircle size={17} className="spin" /> 正在上传</> : <>提交批量处理 <ArrowRight size={17} /></>}
                </button>
              </div>
            </form>
          </>}
          <TaskList batches={batches} full={view === 'history'} onViewAll={() => changeView('history')} loading={loading} error={taskError} />
        </main>
      </div>
    </div>
  );
}

createRoot(document.getElementById('root')).render(<App />);
