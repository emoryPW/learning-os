/**
 * AI 协作与设置: export context for an external AI, import its proposal JSON, preview and confirm it; settings,
 * the API token boundary, backup/restore and the change log.
 *
 * URL state: `?tab=<id>` picks the tab; `?proposal=<id>` (the preview link printed by the API and the CLI) opens
 * that proposal's preview in the 计划提案 tab.
 */
import type { ReactNode } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { useSession } from '../../api';
import { EmptyState, ErrorNotice, Spinner, Tabs } from '../../components/ui';
import { usePageTitle } from '../../lib/usePageTitle';
import { BackupSection } from './BackupSection';
import { ChangeLogSection } from './ChangeLogSection';
import { CollabSection } from './CollabSection';
import { ProposalsSection } from './ProposalsSection';
import { SettingsSection } from './SettingsSection';
import './ai.css';

const TAB_IDS = ['collab', 'proposals', 'settings', 'backup', 'changes'] as const;
type TabId = (typeof TAB_IDS)[number];

function isTabId(value: string | null): value is TabId {
  return value !== null && (TAB_IDS as readonly string[]).includes(value);
}

function NotInitialized() {
  return (
    <EmptyState
      title="还没有学习计划"
      description="AI 协作需要先有计划：请到「今日」选择计划起始日期并生成计划。设置和备份恢复不受影响，可以直接使用。"
      action={
        <Link className="btn btn-primary" to="/">
          去今日页开始
        </Link>
      }
    />
  );
}

/** Renders `children` only once a plan exists; settings and backup never go through this gate. */
function NeedsPlan({ children }: { children: ReactNode }) {
  const session = useSession();
  if (session.isPending) return <Spinner label="正在读取计划状态" />;
  if (session.isError) {
    return <ErrorNotice error={session.error} title="读取计划状态失败" onRetry={() => void session.refetch()} />;
  }
  if (!session.data.initialized) return <NotInitialized />;
  return <>{children}</>;
}

export default function AiPage() {
  usePageTitle('AI 协作与设置');
  const [params, setParams] = useSearchParams();
  const proposalId = params.get('proposal');
  const tabParam = params.get('tab');
  const tab: TabId = proposalId ? 'proposals' : isTabId(tabParam) ? tabParam : 'collab';

  const goTab = (id: string) => setParams(id === 'collab' ? {} : { tab: id });
  const openProposal = (id: string | null) => setParams(id ? { tab: 'proposals', proposal: id } : { tab: 'proposals' });

  const tabs = [
    {
      id: 'collab',
      label: 'AI 协作',
      content: (
        <NeedsPlan>
          <CollabSection onGoProposals={() => goTab('proposals')} onGoSettings={() => goTab('settings')} />
        </NeedsPlan>
      ),
    },
    {
      id: 'proposals',
      label: '计划提案',
      content: (
        <NeedsPlan>
          <ProposalsSection selectedId={proposalId} onOpen={openProposal} onReexport={() => goTab('collab')} />
        </NeedsPlan>
      ),
    },
    { id: 'settings', label: '设置', content: <SettingsSection /> },
    { id: 'backup', label: '备份与恢复', content: <BackupSection /> },
    {
      id: 'changes',
      label: '变更记录',
      content: (
        <NeedsPlan>
          <ChangeLogSection onOpenProposal={(id) => openProposal(id)} />
        </NeedsPlan>
      ),
    },
  ];

  return (
    <div className="page ai-page">
      <header className="ai-page-header">
        <h1>AI 协作与设置</h1>
        <p className="ai-lede">
          把计划和最近执行情况导出给外部 AI，导入它返回的调整提案，预览后由你确认才会生效。本应用不调用任何 AI 服务。
        </p>
      </header>
      <Tabs label="AI 协作与设置" tabs={tabs} value={tab} onChange={goTab} />
    </div>
  );
}
