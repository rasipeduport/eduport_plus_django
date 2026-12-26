import { useState } from 'react';

import { FormDialog } from '@/components/form-dialog';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { TimezoneSelect } from '@/components/sessions/timezone-select';
import { DEFAULT_TIMEZONE } from '@/lib/timezone';
import { cn } from '@/lib/utils';
import api from '@/lib/api';

// Profile columns the dialog edits, in display order. The student code and the
// sign-in email are shown but never sent: the code is the enrolment key and the
// email belongs to the sign-in provider (same rule as the staff details sheet).
// `section` is the profile Overview card a field is shown on.
const FIELDS = [
  { key: 'full_name', label: 'Name', placeholder: 'Full name', required: true },
  { key: 'mobile_number', label: 'Mobile number', placeholder: '+91 98765 43210', inputMode: 'tel', section: 'contact' },
  { key: 'country', label: 'Country', half: true, section: 'contact' },
  { key: 'state', label: 'State', half: true, section: 'contact' },
  { key: 'school_name', label: 'School', section: 'academic' },
  { key: 'grade', label: 'Grade', half: true, section: 'academic' },
  { key: 'syllabus', label: 'Syllabus', half: true, section: 'academic' },
  { key: 'admission_date', label: 'Admission date', type: 'date', section: 'academic' },
];

/**
 * The Overview cards' own edit dialogs: one card's fields only, and only those
 * are sent, so nothing the card does not show is written back. Academic also
 * edits the time zone the card shows (PUT /api/students/ validates it); Joined
 * is the enrolment date and is not editable. Without a section the dialog is
 * the header menu's full Edit Profile.
 */
const SECTIONS = {
  contact: { title: 'Edit Contact', what: 'contact details' },
  academic: { title: 'Edit Academic Details', what: 'academic details', timezone: true },
};

const fieldsOf = (section) => (section ? FIELDS.filter((field) => field.section === section) : FIELDS);

function formFrom(student, section) {
  const values = {};
  for (const field of fieldsOf(section)) values[field.key] = student[field.key] ?? '';
  if (!section) values.remarks_for_mentor = student.remarks_for_mentor ?? '';
  if (SECTIONS[section]?.timezone) values.timezone = student.timezone ?? '';
  return values;
}

/**
 * A centred dialog, like the Hub's other edit dialogs (Reassign Mentor /
 * Tutor): the shared FormDialog shell, with the form submitted by its Save.
 */
export function EditStudentProfileDialog({ student, open, onOpenChange, onSaved, section }) {
  // No section (or an unknown one) is the full Edit Profile.
  const sectionKey = SECTIONS[section] ? section : undefined;
  const sectionInfo = SECTIONS[sectionKey] ?? null;
  const fields = fieldsOf(sectionKey);
  const [form, setForm] = useState(() => formFrom(student, sectionKey));
  const [isSaving, setIsSaving] = useState(false);
  const [error, setError] = useState('');

  // Re-sync the form from the student prop each time the dialog is opened.
  // Adjusting state during render, guarded by the previous open value, is
  // React's recommended alternative to a synchronizing effect.
  const [prevOpen, setPrevOpen] = useState(open);
  if (open !== prevOpen) {
    setPrevOpen(open);
    if (open) {
      setForm(formFrom(student, sectionKey));
      setError('');
    }
  }

  const setField = (key) => (event) => setForm((current) => ({ ...current, [key]: event.target.value }));

  const handleSubmit = async (event) => {
    event.preventDefault();
    setError('');

    if ('full_name' in form && !form.full_name.trim()) {
      setError('Name is required');
      return;
    }

    // Blank text clears the column; the API stores it as null. The time zone
    // is sent only when it changed ("Not set" clears it).
    const payload = { id: student.id };
    for (const [key, value] of Object.entries(form)) {
      if (key === 'timezone') {
        if (value !== (student.timezone ?? '')) payload.timezone = value || null;
      } else {
        payload[key] = value.trim() || null;
      }
    }

    setIsSaving(true);
    try {
      await api.put('/api/students/', payload);
      onSaved?.();
      onOpenChange(false);
    } catch (err) {
      setError(err.response?.data?.message || 'Failed to update student');
    } finally {
      setIsSaving(false);
    }
  };

  const email = student.profile?.email;
  const formId = `edit-student-${sectionKey ?? 'profile'}`;

  return (
    <FormDialog
      open={open}
      onOpenChange={onOpenChange}
      title={sectionInfo?.title ?? 'Edit Profile'}
      description={
        sectionInfo
          ? `Update the ${sectionInfo.what} for ${student.student_code}.`
          : `Update the enrolment details for ${student.student_code}${email ? ` (${email})` : ''}. The student ID and sign-in email cannot be changed here.`
      }
      error={error}
      formId={formId}
      confirmLabel="Save changes"
      pending={isSaving}
      // A card's editor is as wide as Reassign Mentor / Tutor; the full profile has room for more fields.
      size={sectionInfo ? 'sm' : 'md'}
    >
      <form id={formId} onSubmit={handleSubmit} className="grid grid-cols-2 gap-4 py-2">
        {fields.map((field) => (
          <div key={field.key} className={cn('grid gap-2', !field.half && 'col-span-2')}>
            <Label htmlFor={`profile-${field.key}`}>{field.label}</Label>
            <Input
              id={`profile-${field.key}`}
              type={field.type}
              inputMode={field.inputMode}
              value={form[field.key]}
              onChange={setField(field.key)}
              placeholder={field.placeholder}
              disabled={isSaving}
              required={field.required}
            />
          </div>
        ))}
        {'timezone' in form ? (
          <div className="col-span-2 grid gap-2">
            <Label htmlFor="profile-timezone">Time zone</Label>
            <TimezoneSelect
              id="profile-timezone"
              ariaLabel={null}
              value={form.timezone}
              onValueChange={(value) => setForm((current) => ({ ...current, timezone: value }))}
              allowNotSet
              size="default"
              className="w-full"
              disabled={isSaving}
            />
            <p className="text-muted-foreground text-xs">
              Class times are shown to the student in this zone. Not set means {DEFAULT_TIMEZONE}.
            </p>
          </div>
        ) : null}
        {'remarks_for_mentor' in form ? (
          <div className="col-span-2 grid gap-2">
            <Label htmlFor="profile-remarks">Remarks for mentor</Label>
            <textarea
              id="profile-remarks"
              value={form.remarks_for_mentor}
              onChange={setField('remarks_for_mentor')}
              disabled={isSaving}
              rows={3}
              className="border-input placeholder:text-muted-foreground focus-visible:border-ring focus-visible:ring-ring/50 dark:bg-input/30 w-full min-w-0 rounded-md border bg-transparent px-3 py-2 text-base shadow-xs outline-none transition-[color,box-shadow] focus-visible:ring-[3px] disabled:cursor-not-allowed disabled:opacity-50 md:text-sm"
            />
          </div>
        ) : null}
      </form>
    </FormDialog>
  );
}
