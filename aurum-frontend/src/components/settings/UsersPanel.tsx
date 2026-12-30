import { useState, type FormEvent } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useNavigate } from 'react-router-dom';
import { Button } from '@/components/common/Button';
import { Badge } from '@/components/common/Badge';
import { Select } from '@/components/common/Select';
import { SettingRow } from '@/components/common/SettingRow';
import { createUser, listUsers, setUserAccounts, type ManagedUser } from '@/services/authService';
import { toast } from '@/stores/toastStore';
import { describeError } from '@/utils/errors';
import { formatDateTime } from '@/utils/format';

const ROLES: { value: ManagedUser['role']; label: string }[] = [
  { value: 'admin', label: 'Administrator' },
  { value: 'trader', label: 'Trader' },
  { value: 'reviewer', label: 'Reviewer' },
  { value: 'observer', label: 'Observer' },
];

/** "492093735, 486472520" -> ["486472520", "492093735"]; anything that is not digits is kept so the backend can refuse it. */
function parseAccounts(text: string): string[] {
  return [...new Set(text.split(/[\s,;]+/).map((a) => a.trim()).filter(Boolean))].sort();
}

const scopeText = (scope: string[] | null) => (scope === null ? 'Every account' : scope.join(', '));

function AccountsEditor({ user, mayGrantAll, onSignedOutYou }: { user: ManagedUser; mayGrantAll: boolean; onSignedOutYou: () => void }) {
  const qc = useQueryClient();
  const [editing, setEditing] = useState(false);
  const [text, setText] = useState(user.accountScope?.join(', ') ?? '');
  const save = useMutation({
    mutationFn: (accounts: string[] | null) => setUserAccounts(user.username, accounts),
    onSuccess: (r) => {
      setEditing(false);
      void qc.invalidateQueries({ queryKey: ['auth-users'] });
      toast({ tone: 'success', title: `${user.username}: ${scopeText(r.user.accountScope)}`, description: 'Their sessions ended; the new limit applies from their next sign-in.' });
      if (r.signedOutYou) onSignedOutYou();
    },
    onError: (e) => toast({ tone: 'error', title: 'Accounts not changed', description: describeError(e).description }),
  });
  if (!editing) {
    return (
      <Button size="sm" variant="ghost" disabled={!user.manageable} disabledReason="Outside the accounts you can use" onClick={() => setEditing(true)}>
        Change accounts
      </Button>
    );
  }
  const accounts = parseAccounts(text);
  return (
    <div className="flex flex-wrap items-center gap-2">
      <input
        className="field w-56"
        aria-label={`Accounts for ${user.username}`}
        placeholder="MT5 account number(s)"
        value={text}
        onChange={(e) => setText(e.target.value)}
      />
      <Button size="sm" loading={save.isPending} disabled={accounts.length === 0} disabledReason="Enter at least one account number" onClick={() => save.mutate(accounts)}>
        Save
      </Button>
      {mayGrantAll && (
        <Button size="sm" variant="ghost" loading={save.isPending} onClick={() => save.mutate(null)}>
          Every account
        </Button>
      )}
      <Button size="sm" variant="ghost" onClick={() => setEditing(false)}>
        Cancel
      </Button>
    </div>
  );
}

function CreateForm({ ownScope }: { ownScope: string[] | null }) {
  const qc = useQueryClient();
  const [username, setUsername] = useState('');
  const [displayName, setDisplayName] = useState('');
  const [password, setPassword] = useState('');
  const [role, setRole] = useState<ManagedUser['role']>('admin');
  const [accounts, setAccounts] = useState<string>(ownScope?.length === 1 ? (ownScope[0] ?? '') : '');
  const create = useMutation({
    mutationFn: () => createUser({ username, password, role, displayName: displayName || undefined, accounts: parseAccounts(accounts) }),
    onSuccess: (r) => {
      setPassword('');
      setUsername('');
      setDisplayName('');
      void qc.invalidateQueries({ queryKey: ['auth-users'] });
      toast({ tone: 'success', title: `Login ${r.user.username} created`, description: `Accounts: ${scopeText(r.user.accountScope)}. Give them the password yourself.` });
    },
    onError: (e) => toast({ tone: 'error', title: 'Login not created', description: describeError(e).description }),
  });
  const submit = (e: FormEvent) => {
    e.preventDefault();
    create.mutate();
  };
  const needsAccount = ownScope !== null && parseAccounts(accounts).length === 0;
  return (
    <form className="grid gap-2 sm:grid-cols-2" onSubmit={submit} aria-label="Create a login">
      <label className="grid gap-1 text-xs text-neutral">
        Username
        <input className="field" autoComplete="off" required value={username} onChange={(e) => setUsername(e.target.value)} />
      </label>
      <label className="grid gap-1 text-xs text-neutral">
        Display name
        <input className="field" autoComplete="off" value={displayName} onChange={(e) => setDisplayName(e.target.value)} />
      </label>
      <label className="grid gap-1 text-xs text-neutral">
        Password (12+ characters)
        <input className="field" type="password" autoComplete="new-password" required value={password} onChange={(e) => setPassword(e.target.value)} />
      </label>
      <Select label="Role" value={role} options={ROLES} onChange={(v) => setRole(v as ManagedUser['role'])} />
      <label className="grid gap-1 text-xs text-neutral sm:col-span-2">
        Trading account(s) this login may use{ownScope === null ? ' (leave empty for every account)' : ''}
        <input className="field" autoComplete="off" placeholder="e.g. 486472520" value={accounts} onChange={(e) => setAccounts(e.target.value)} />
      </label>
      <div className="sm:col-span-2">
        <Button type="submit" size="sm" loading={create.isPending} disabled={!username || !password || needsAccount} disabledReason={needsAccount ? 'Choose an account' : 'Enter a username and password'}>
          Create login
        </Button>
      </div>
    </form>
  );
}

/**
 * Settings > Users (administrators with users:manage). Create logins and limit each one to its own trading account(s).
 * The backend enforces every rule: an administrator limited to some accounts manages only logins inside those accounts.
 */
export function UsersPanel() {
  const navigate = useNavigate();
  const q = useQuery({ queryKey: ['auth-users'], queryFn: ({ signal }) => listUsers(signal) });
  if (q.isLoading) return <p className="py-4 text-sm text-neutral">Loading users…</p>;
  if (q.error || !q.data) return <p className="py-4 text-sm text-down">{describeError(q.error).description}</p>;
  const { users, you } = q.data;
  return (
    <>
      <SettingRow
        title="Logins"
        description="Each person signs in with their own login and sees, approves and trades only the accounts listed for them. Changing someone's accounts signs them out."
      >
        <ul className="grid gap-3" aria-label="Users">
          {users.map((u) => (
            <li key={u.id} className="grid gap-1.5 rounded-md border border-line-soft p-3">
              <div className="flex flex-wrap items-center gap-2">
                <span className="text-sm font-medium text-ink">{u.displayName}</span>
                <span className="num text-xs text-neutral">{u.username}</span>
                <Badge>{ROLES.find((r) => r.value === u.role)?.label ?? u.role}</Badge>
                {!u.isActive && <Badge>Disabled</Badge>}
                {u.username === you.username && <Badge>You</Badge>}
              </div>
              <p className="text-xs text-ink-muted">
                Accounts: <span className="num">{scopeText(u.accountScope)}</span>
                {' · '}Last sign-in: {u.lastLoginAt ? formatDateTime(u.lastLoginAt) : 'never'}
              </p>
              <AccountsEditor user={u} mayGrantAll={you.accountScope === null} onSignedOutYou={() => navigate('/login')} />
            </li>
          ))}
        </ul>
      </SettingRow>
      <SettingRow
        title="Create a login"
        description="The password is sent once to the backend and stored only as a hash. People change their own username or password in Settings > Security. Disable, re-enable or reset someone else's password with python -m aurum.cli users."
      >
        <CreateForm ownScope={you.accountScope} />
      </SettingRow>
    </>
  );
}
