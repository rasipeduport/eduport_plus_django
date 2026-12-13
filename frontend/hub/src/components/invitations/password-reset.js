/**
 * Whether an administrator's Reset Password left this activated account a temporary password the
 * student has not replaced yet. An accepted invitation keeps a temporary password only from a reset
 * (activation erases the first one), and the student setting their own password erases it again
 * (backend credentials_available). The row's "Password reset required" badge and the page's
 * Password Reset Required count both use this.
 */
export const passwordResetRequired = (invitation) =>
  invitation.status === 'ACCEPTED' && Boolean(invitation.credentials_available);
