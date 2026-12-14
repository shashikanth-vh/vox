import { useState } from 'react';
import { ToggleButtonGroup, ToggleButton } from '@mui/material';
import TableRowsIcon from '@mui/icons-material/TableRows';
import GridViewIcon from '@mui/icons-material/GridView';
import SubTabs, { type SubTab } from '../../components/common/SubTabs';
import { useSearch } from '../../context/SearchContext';
import ClientsPage from '../Clients/ClientsPage';
import FIMasterPage from '../FIMaster/FIMasterPage';
import EmployeesPage from '../Employees/EmployeesPage';
import ProspectsPage from '../Prospects/ProspectsPage';
import ReconciliationPage from './ReconciliationPage';
import DocumentsExplorer from './DocumentsExplorer';
import { useAuth } from '../../auth/AuthContext';
import { canSee } from '../../auth/rbac';

// v15 🗂 Masters — Clients + FI Master + Employees behind an inner sub-switch. Only
// the sub-tabs the role can see are shown; RBAC mirrors the old individual tabs.
const SUBS: (SubTab & { tab: string })[] = [
  { id: 'clients', label: 'Clients', icon: '👥', tab: 'clients' },
  { id: 'fi', label: 'FI Master', icon: '🏦', tab: 'fi' },
  { id: 'emp', label: 'Employees', icon: '🧑‍💼', tab: 'emp' },
  // The prospect universe — curated market lists, one step upstream of a lead.
  { id: 'prospects', label: 'Prospects', icon: '🧭', tab: 'prospects' },
  // Import reconciliation. NOT in the view matrix: the register restricts these
  // endpoints to an Admin or Management identity, so the tab mirrors that rule exactly
  // rather than inventing a view row a role could be granted independently — a tab that
  // offers only refusals is worse than no tab.
  { id: 'recon', label: 'Reconciliation', icon: '🧾', tab: 'recon' },
  // Every company's Data Register as a file explorer. Whoever may see companies (the
  // clients view) may browse their documents; the register applies the same scope.
  { id: 'docs', label: 'Documents', icon: '📁', tab: 'clients' },
];

export default function MastersPage() {
  const { user } = useAuth();
  const senior = user.roles.includes('Admin') || user.roles.includes('Management');
  const visible = SUBS.filter((s) => (s.tab === 'recon' ? senior : canSee(user.roles, s.tab)));
  const [sub, setSub] = useState(visible[0]?.id ?? 'clients');
  const active = visible.some((s) => s.id === sub) ? sub : visible[0]?.id;
  // The view toggle lives on the sub-tab line and drives FI Master / Employees.
  // (Clients has only a table, so no toggle there.) Reset to table on sub change.
  const [mode, setMode] = useState<'table' | 'cards'>('table');
  // A term typed for the Clients tab must not filter the FI Master a click later (B24).
  const { setSearch } = useSearch();
  const changeSub = (id: string) => { setSub(id); setMode('table'); setSearch(''); };
  const hasToggle = active === 'fi' || active === 'emp';

  const toggle = hasToggle ? (
    <ToggleButtonGroup exclusive size="small" value={mode} onChange={(_, v) => v && setMode(v)}>
      <ToggleButton value="table"><TableRowsIcon fontSize="small" sx={{ mr: 0.5 }} />Table view</ToggleButton>
      <ToggleButton value="cards"><GridViewIcon fontSize="small" sx={{ mr: 0.5 }} />Card view</ToggleButton>
    </ToggleButtonGroup>
  ) : null;

  return (
    <>
      <SubTabs items={visible} value={active} onChange={changeSub} right={toggle} />
      {active === 'clients' && <ClientsPage />}
      {active === 'fi' && <FIMasterPage mode={mode} onModeChange={setMode} />}
      {active === 'emp' && <EmployeesPage mode={mode} onModeChange={setMode} />}
      {active === 'prospects' && <ProspectsPage />}
      {active === 'recon' && <ReconciliationPage />}
      {active === 'docs' && <DocumentsExplorer />}
    </>
  );
}
