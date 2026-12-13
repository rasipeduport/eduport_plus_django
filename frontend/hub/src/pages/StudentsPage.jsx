import { useCallback, useEffect, useState } from 'react';
import { Loader2 } from 'lucide-react';

import api from '@/lib/api';
import { Notice } from '@/components/page/states';
import { StudentsTable } from '@/components/students/students-table';

// The caller's permissions (App.jsx, from /me) pick the column set and
// actions, while the API decides which rows come back.
export default function StudentsPage({ user }) {
  const [students, setStudents] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  // A row action's confirmation (a status change), until dismissed.
  const [notice, setNotice] = useState('');

  const fetchStudents = useCallback(async () => {
    setError('');
    try {
      const response = await api.get('/api/students/');
      setStudents(response.data);
    } catch (err) {
      setError(err.response?.data?.message || 'Failed to load students list.');
    }
  }, []);

  const handleChanged = useCallback(
    (message) => {
      if (typeof message === 'string' && message) setNotice(message);
      fetchStudents();
    },
    [fetchStudents]
  );

  useEffect(() => {
    let active = true;

    (async () => {
      await fetchStudents();
      if (active) setLoading(false);
    })();

    return () => {
      active = false;
    };
  }, [fetchStudents]);

  if (loading) {
    return (
      <div className="flex h-96 items-center justify-center">
        <Loader2 className="text-muted-foreground size-8 animate-spin" />
      </div>
    );
  }

  return (
    <div className="container mx-auto px-4 py-16">
      {error && <p className="text-destructive mb-4 text-sm">{error}</p>}
      {notice ? (
        <Notice className="mb-4" onDismiss={() => setNotice('')}>
          {notice}
        </Notice>
      ) : null}

      <StudentsTable students={students} user={user} onChanged={handleChanged} />
    </div>
  );
}
