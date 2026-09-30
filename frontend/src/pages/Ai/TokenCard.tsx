/**
 * API token and permission boundaries. The page never reads the current token; a rotated token lives only in
 * this component's state while the dialog is open (never in the query cache or browser storage).
 */
import { useState } from 'react';
import { useRotateApiToken } from '../../api';
import { Button, Card, Dialog, ErrorNotice } from '../../components/ui';
import { CopyFallback, useCopy } from './copy';

const CLI_LINES = [
  'cd learning-os/backend',
  '.venv/bin/python -m app.cli export-context --out ./ai-context',
  '.venv/bin/python -m app.cli submit-proposal proposal.json',
  '.venv/bin/python -m app.cli token show',
].join('\n');

function RotateDialog({ open, onClose }: { open: boolean; onClose: () => void }) {
  const rotate = useRotateApiToken();
  const { fallback, copy, dismiss } = useCopy();
  const [token, setToken] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);

  const close = () => {
    setToken(null);
    setNote(null);
    dismiss();
    rotate.reset();
    onClose();
  };

  const confirm = () =>
    rotate.mutate(undefined, {
      onSuccess: (res) => {
        setToken(res.token);
        setNote(res.note);
        // Drop the mutation's copy right away; only this dialog's state holds the token.
        rotate.reset();
      },
    });

  if (token) {
    return (
      <Dialog
        open={open}
        onClose={close}
        title="新的 API token"
        description="这是新 token 唯一一次在页面上显示。"
        footer={
          <Button variant="primary" onClick={close}>
            我已保存，关闭
          </Button>
        }
      >
        <div className="ai-stack">
          <div className="ai-token-row">
            <input
              className="control ai-mono"
              aria-label="新的 API token"
              readOnly
              value={token}
              onFocus={(e) => e.currentTarget.select()}
            />
            <Button onClick={() => void copy(token, '新 token')}>复制</Button>
          </div>
          {fallback !== null && <CopyFallback text={fallback} label="新的 API token" onDismiss={dismiss} />}
          <div className="ai-notice-warn" role="note">
            <p>{note ?? '旧 token 已立即失效。请现在保存新 token，它不会再次显示。'}</p>
            <p>
              关闭后页面不会再显示它，浏览器也不会保存它。它只存放在数据目录的 api_token 文件里（仅本机用户可读），需要时可以运行
              <code className="ai-code">token show</code> 查看。不要把它发给远程聊天服务。
            </p>
          </div>
        </div>
      </Dialog>
    );
  }

  return (
    <Dialog
      open={open}
      onClose={close}
      title="轮换 API token？"
      description="轮换后旧 token 立即失效，正在使用它的脚本或本机 agent 需要换成新 token。"
      footer={
        <>
          <Button variant="ghost" onClick={close}>
            取消
          </Button>
          <Button variant="danger" onClick={confirm} loading={rotate.isPending}>
            确认轮换
          </Button>
        </>
      }
    >
      <p>新 token 只会在下一步显示一次，请准备好保存的位置。网页本身不需要 token，轮换不影响你在浏览器里的使用。</p>
      {rotate.isError && <ErrorNotice error={rotate.error} title="轮换失败" />}
    </Dialog>
  );
}

export function TokenCard() {
  const [open, setOpen] = useState(false);
  return (
    <Card title="API token 与权限边界">
      <div className="ai-stack">
        <p>
          本机的脚本、命令行或 agent 通过本地 API 访问时使用 API token（请求头 <code className="ai-code">Authorization: Bearer
          &lt;token&gt;</code>）。token 保存在数据目录的 <code className="ai-code">api_token</code> 文件中；网页不需要它，也从不显示或保存当前 token。
        </p>
        <div className="ai-share-grid">
          <section aria-labelledby="ai-token-can">
            <h3 id="ai-token-can" className="ai-h3">
              token 可以
            </h3>
            <ul className="ai-list ai-list-plain">
              <li>读取计划、模板、effort 摘要和默认隐私级别的 AI 上下文</li>
              <li>提交计划调整提案（只会存为待确认，不改变计划）</li>
              <li>查看提案预览和最近的计划变更记录</li>
            </ul>
          </section>
          <section aria-labelledby="ai-token-cannot">
            <h3 id="ai-token-cannot" className="ai-h3">
              token 不能（只能由你在浏览器里操作）
            </h3>
            <ul className="ai-list ai-list-plain">
              <li>应用、拒绝或重新预览提案</li>
              <li>修改计划、实际投入记录、计时器、复盘或设置</li>
              <li>导出备注、链接和复盘，备份或恢复数据，轮换 token</li>
            </ul>
          </section>
        </div>
        <div className="ai-notice-warn" role="note">
          <p>
            本地 API 只监听 127.0.0.1。ChatGPT、Claude 网页版等远程聊天服务连不到你电脑上的 localhost，建立本地 API
            并不会让它们获得任何访问权限。和它们协作，请使用「AI 协作」里的导出 → 发送 → 导入流程。
          </p>
        </div>
        <div>
          <h3 className="ai-h3">命令行（在 backend 目录的虚拟环境中运行）</h3>
          <pre className="ai-pre">{CLI_LINES}</pre>
          <p className="ai-muted">
            submit-proposal 会打印预览地址，需要在本页确认后才会生效；命令行不能应用提案。完整接口见
            <a href="/api/docs" target="_blank" rel="noreferrer">
              API 文档（/api/docs）
            </a>
            和 docs/AGENT_API.md。
          </p>
        </div>
        <div className="ai-actions">
          <Button variant="danger" onClick={() => setOpen(true)}>
            轮换 API token…
          </Button>
        </div>
      </div>
      {open && <RotateDialog open={open} onClose={() => setOpen(false)} />}
    </Card>
  );
}
