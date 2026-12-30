import { useState, type FormEvent } from 'react';
import { useMutation } from '@tanstack/react-query';
import { useNavigate } from 'react-router-dom';
import { Button } from '@/components/common/Button';
import { changeOwnLogin } from '@/services/authService';
import { useSignOut } from '@/hooks/useSession';
import { toast } from '@/stores/toastStore';
import { describeError } from '@/utils/errors';

/**
 * Settings > Security: change your own username, display name and/or password. The current password is always needed.
 * The login keeps its role, accounts, approvals and Telegram link. Every session of it ends, so you sign in again.
 */
export function OwnLoginForm({ username, displayName }: { username: string; displayName: string }) {
  const navigate = useNavigate();
  const signOut = useSignOut();
  const [newName, setNewName] = useState(username);
  const [name, setName] = useState(displayName);
  const [current, setCurrent] = useState('');
  const [next, setNext] = useState('');
  const [repeat, setRepeat] = useState('');
  const save = useMutation({
    mutationFn: () =>
      changeOwnLogin({
        currentPassword: current,
        username: newName.trim().toLowerCase() !== username ? newName.trim() : undefined,
        displayName: name.trim() && name.trim() !== displayName ? name.trim() : undefined,
        newPassword: next || undefined,
      }),
    onSuccess: (r) => {
      setCurrent('');
      setNext('');
      setRepeat('');
      toast({ tone: 'success', title: 'Login updated', description: `Sign in again as ${r.user.username}${next ? ' with your new password' : ''}.` });
      void signOut().then(() => navigate('/login'));
    },
    onError: (e) => {
      setCurrent('');
      toast({ tone: 'error', title: 'Login not changed', description: describeError(e).description });
    },
  });
  const mismatch = next !== repeat;
  const changed = newName.trim().toLowerCase() !== username || (name.trim() !== '' && name.trim() !== displayName) || next !== '';
  const submit = (e: FormEvent) => {
    e.preventDefault();
    save.mutate();
  };
  return (
    <form className="grid gap-2 sm:grid-cols-2" onSubmit={submit} aria-label="Change your login">
      <label className="grid gap-1 text-xs text-neutral">
        Username
        <input className="field" autoComplete="username" required value={newName} onChange={(e) => setNewName(e.target.value)} />
      </label>
      <label className="grid gap-1 text-xs text-neutral">
        Display name
        <input className="field" autoComplete="off" value={name} onChange={(e) => setName(e.target.value)} />
      </label>
      <label className="grid gap-1 text-xs text-neutral">
        New password (12+ characters, leave empty to keep it)
        <input className="field" type="password" autoComplete="new-password" value={next} onChange={(e) => setNext(e.target.value)} />
      </label>
      <label className="grid gap-1 text-xs text-neutral">
        Repeat new password
        <input className="field" type="password" autoComplete="new-password" value={repeat} onChange={(e) => setRepeat(e.target.value)} />
      </label>
      <label className="grid gap-1 text-xs text-neutral sm:col-span-2">
        Current password
        <input className="field" type="password" autoComplete="current-password" required value={current} onChange={(e) => setCurrent(e.target.value)} />
      </label>
      <div className="sm:col-span-2">
        <Button
          type="submit"
          size="sm"
          loading={save.isPending}
          disabled={!changed || !current || mismatch}
          disabledReason={mismatch ? 'The new passwords do not match' : !changed ? 'Change the username, display name or password' : 'Enter your current password'}
        >
          Save and sign in again
        </Button>
      </div>
    </form>
  );
}
