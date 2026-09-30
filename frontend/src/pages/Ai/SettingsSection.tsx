import { useState, type FormEvent } from 'react';
import { Link } from 'react-router-dom';
import { useLogout, useSettings, useUpdateSettings, type Settings } from '../../api';
import { Button, Card, ErrorNotice, Input, Spinner, Textarea } from '../../components/ui';
import { TokenCard } from './TokenCard';
import { parseJsonObject } from './files';
import { isPlainObject } from './format';

export function SettingsSection() {
  const query = useSettings();
  return <div className="ai-stack-lg">
    {query.isPending ? <Spinner /> : query.isError ? <ErrorNotice error={query.error} /> : <SettingsForm initial={query.data} />}
    <TokenCard />
    <LogoutCard />
  </div>;
}

function LogoutCard() {
  const logout = useLogout();
  return <Card title="本机登录"><div className="ai-stack">
    <p id="logout-note">「退出登录」会让<strong>所有浏览器</strong>一起退出，包括其他浏览器和已经被复制走的登录会话；再次登录请在终端运行 <code>make open</code>。</p>
    <p>如果怀疑登录密钥本身泄露了，请在终端运行 <code>python -m app.cli login-key rotate</code> 换一把新的密钥。</p>
    <div><Button onClick={() => logout.mutate()} loading={logout.isPending} aria-describedby="logout-note">退出登录</Button></div>
    {logout.isError && <ErrorNotice error={logout.error} />}
  </div></Card>;
}

function SettingsForm({ initial }: { initial: Settings }) {
  const [timezone, setTimezone] = useState(initial.timezone);
  const [window, setWindow] = useState(initial.day_window);
  const [levels, setLevels] = useState(initial.effort_levels);
  const [stale, setStale] = useState(initial.timer_stale_minutes);
  const [includeClass, setIncludeClass] = useState(initial.include_class_default);
  const [goals, setGoals] = useState(JSON.stringify(initial.goals, null, 2));
  const [error, setError] = useState<unknown>(null);
  const save = useUpdateSettings();
  async function submit(e: FormEvent) {
    e.preventDefault(); setError(null);
    const parsed = parseJsonObject(goals, { maxBytes: 16 * 1024, label: '目标与约束 JSON' });
    if (!parsed.ok) { setError(parsed.error); return; }
    if (!isPlainObject(parsed.value)) return;
    try {
      await save.mutateAsync({ timezone, day_window: window, effort_levels: levels, timer_stale_minutes: stale, include_class_default: includeClass, goals: parsed.value });
    } catch (err) { setError(err); }
  }
  return <Card title="记录口径与偏好"><form className="ai-stack" onSubmit={submit}>
    <p>权重只是你自定义的记录口径，不是科学生产力评分；修改只影响之后的新记录，过去记录保留保存时的权重快照。</p>
    <div className="ai-form-row">{Object.entries(levels).map(([key, level]) => <Input key={key} label={`${level.label}权重`} type="number" min={0} max={2} step={0.05} required disabled={key === 'rest'} value={level.weight} onChange={(e) => setLevels({ ...levels, [key]: { ...level, weight: Number(e.target.value) } })} />)}</div>
    <Input label="IANA 时区" required value={timezone} onChange={(e) => setTimezone(e.target.value)} hint="例如 America/Chicago。切换会改变按日汇总的日期，不改变保存的 UTC 时间点。" />
    <div className="ai-form-row"><Input label="每日窗口开始" type="time" required value={window.start} onChange={(e) => setWindow({ ...window, start: e.target.value })} /><Input label="每日窗口结束" type="time" required value={window.end} onChange={(e) => setWindow({ ...window, end: e.target.value })} /></div>
    <Input label="计时需核对阈值（分钟）" type="number" required min={5} max={240} value={stale} onChange={(e) => setStale(Number(e.target.value))} />
    <label className="ai-check"><input type="checkbox" checked={includeClass} onChange={(e) => setIncludeClass(e.target.checked)} />统计默认包含已确认的课堂投入</label>
    <details><summary>编辑当前目标与约束</summary><Textarea label="目标与约束 JSON" rows={12} value={goals} onChange={(e) => setGoals(e.target.value)} hint="只接受 JSON 数据，不执行代码。保留需要的字段，修改毕业时间、求职目标或方向比例。" /></details>
    <p>课程生效日期请在<Link to="/week">周计划</Link>修改，以保留版本和审计。</p>
    <div><Button type="submit" variant="primary" loading={save.isPending}>保存设置</Button></div>
    {error != null && <ErrorNotice error={error} />}{save.isSuccess && <p role="status">设置已保存；历史投入权重未被改写。</p>}
  </form></Card>;
}
