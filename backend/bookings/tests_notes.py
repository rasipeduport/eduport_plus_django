"""
Staff's notes on one child, before and after they enroll (bookings.notes): the
enquiry's (LeadNote) and the student profile's (StudentNote) are read as one
discussion in both places, each staying under its own table's rules.
"""
from datetime import timedelta

from django.contrib.auth.models import Permission
from django.utils import timezone

from accounts.models import RoleGroup
from sales.tests_payments import account_for
from students.models import Student, StudentNote

from .models import LeadNote
from .tests_booking import account, link
from .tests_tutor_bookings import TutorBookingsTestCase, detail_url


class CommonNotesTests(TutorBookingsTestCase):
    def setUp(self):
        super().setUp()
        self.mentor = account('mentor_mia', role='MENTOR')
        self.booking = self.book('Riya', tutor=self.tutor_a, ref=link(self.bde).token)
        self.lead = self.booking.lead
        self.bde_url = f'/api/bde/enquiries/{self.lead.pk}/notes/'
        self.lead_url = f'/api/leads/{self.lead.pk}/notes/'
        self.tutor_url = f'{detail_url(self.booking)}notes/'

    def post(self, user, url, body):
        self.client.force_authenticate(user=user)
        res = self.client.post(url, {'body': body}, format='json')
        self.assertEqual(res.status_code, 201, res.content)
        return res.json()

    def enroll(self, tutor=None, mentor=None):
        """Riya's student, as the enrollment of her enquiry's sale leaves it: every note so far is a day older."""
        for note in LeadNote.objects.all():
            LeadNote.objects.filter(pk=note.pk).update(created_at=note.created_at - timedelta(days=1))
        self.student = Student.objects.create(
            profile=account('EDP00900', role='STUDENT'), student_code='EDP00900', full_name='Riya',
            mentor=mentor or self.mentor, tutor=tutor or self.tutor_a, total_class_quota=10,
        )
        enrolled = account_for(self.lead)
        enrolled.student = self.student
        enrolled.save(update_fields=['student'])
        self.profile_url = f'/api/students/{self.student.pk}/notes/'

    def read(self, user, url):
        """(body, written before the enrollment) of each note ``user`` is given at ``url``, in order."""
        res = self.get(user, url)
        self.assertEqual(res.status_code, 200, res.content)
        rows = res.json().get('results', res.json().get('notes'))
        return [(row['body'], row['before_enrollment']) for row in rows]

    def test_an_enquiry_nobody_enrolled_from_keeps_its_own_notes(self):
        self.post(self.bde, self.bde_url, 'Asked for evenings')
        for user, url in ((self.bde, self.bde_url), (self.admin, self.lead_url), (self.tutor_a, self.tutor_url)):
            self.assertEqual(self.read(user, url), [('Asked for evenings', False)])

    def test_notes_from_before_and_after_are_one_discussion_in_both_places(self):
        self.post(self.bde, self.bde_url, 'Asked for evenings')
        self.enroll()
        self.post(self.mentor, self.profile_url, 'Weak in algebra')
        # The BDE goes on writing from the enquiry: after the enrollment, so not marked as before it.
        self.post(self.bde, self.bde_url, 'Parent called again')
        oldest_first = [('Asked for evenings', True), ('Weak in algebra', False), ('Parent called again', False)]
        for user, url in ((self.bde, self.bde_url), (self.admin, self.lead_url), (self.tutor_a, self.tutor_url)):
            self.assertEqual(self.read(user, url), oldest_first, user)
        for user in (self.admin, self.mentor, self.tutor_a):
            self.assertEqual(self.read(user, self.profile_url), oldest_first[::-1], user)

    def test_the_answer_to_a_new_note_holds_both_sides(self):
        self.enroll()
        self.post(self.mentor, self.profile_url, 'Weak in algebra')
        answer = self.post(self.bde, self.bde_url, 'Told the parent')
        self.assertEqual([row['body'] for row in answer['results']], ['Weak in algebra', 'Told the parent'])
        self.assertEqual([row['author_role_label'] for row in answer['results']], ['Mentor', 'BDE'])
        self.assertEqual(answer['count'], 2)

    def test_enquiry_notes_are_read_only_on_the_profile(self):
        self.post(self.admin, self.lead_url, 'Discount agreed')
        self.enroll()
        self.post(self.admin, self.profile_url, 'Start with fractions')
        own, enquiry = self.get(self.admin, self.profile_url).json()['notes']
        self.assertEqual((own['can_edit'], own['can_delete']), (True, True))
        self.assertEqual((enquiry['can_edit'], enquiry['can_delete'], enquiry['edited_at']), (False, False, None))
        self.assertEqual((enquiry['author_role'], set(enquiry)), ('ADMIN', set(own)))
        url = f"/api/students/notes/{enquiry['id']}/"
        self.assertEqual(self.client.patch(url, {'body': 'Rewritten'}, format='json').status_code, 404)
        self.assertEqual(self.client.delete(url).status_code, 404)
        self.assertEqual(LeadNote.objects.get().body, 'Discount agreed')

    def test_an_edited_or_deleted_profile_note_changes_on_the_enquiry_too(self):
        self.enroll()
        note = self.post(self.mentor, self.profile_url, 'Weak in algebra')['note']
        url = f"/api/students/notes/{note['id']}/"
        self.assertEqual(self.client.patch(url, {'body': 'Strong in algebra'}, format='json').status_code, 200)
        row, = self.get(self.bde, self.bde_url).json()['results']
        self.assertEqual((row['body'], row['edited']), ('Strong in algebra', True))
        self.client.force_authenticate(user=self.mentor)
        self.assertEqual(self.client.delete(url).status_code, 200)
        self.assertEqual(self.read(self.bde, self.bde_url), [])

    def test_a_demo_tutor_whose_student_it_is_not_keeps_only_the_notes_from_before(self):
        self.post(self.bde, self.bde_url, 'Asked for evenings')
        self.enroll(tutor=self.tutor_b)
        self.post(self.mentor, self.profile_url, 'Weak in algebra')
        self.post(self.bde, self.bde_url, 'Fee reminder sent')
        self.assertEqual(self.read(self.tutor_a, self.tutor_url), [('Asked for evenings', True)])
        # What they add themselves does not vanish from their own page, and reaches everyone else.
        self.post(self.tutor_a, self.tutor_url, 'She liked the demo')
        self.assertEqual(self.read(self.tutor_a, self.tutor_url), [('Asked for evenings', True), ('She liked the demo', False)])
        self.assertIn(('She liked the demo', False), self.read(self.tutor_b, self.profile_url))
        self.assertEqual(self.get(self.tutor_a, self.profile_url).status_code, 404)

    def test_who_may_open_neither_place_is_given_nothing(self):
        self.post(self.bde, self.bde_url, 'Asked for evenings')
        self.enroll()
        other_bde, other_mentor = account('bde_two', role='BDE'), account('mentor_max', role='MENTOR')
        self.assertEqual(self.get(other_bde, self.bde_url).status_code, 404)
        self.assertEqual(self.get(self.tutor_b, self.tutor_url).status_code, 404)
        self.assertEqual(self.get(other_mentor, self.profile_url).status_code, 404)
        self.assertEqual(self.get(self.bde, self.profile_url).status_code, 403)
        self.assertEqual(self.get(self.student.profile, self.profile_url).status_code, 403)

    def test_an_administrator_who_may_not_read_student_notes_is_not_given_them_on_the_enquiry(self):
        self.post(self.bde, self.bde_url, 'Asked for evenings')
        self.enroll()
        self.post(self.mentor, self.profile_url, 'Weak in algebra')
        RoleGroup.objects.get(role='ADMIN').group.permissions.remove(Permission.objects.get(codename='view_student_notes'))
        self.assertEqual(self.read(self.admin, self.lead_url), [('Asked for evenings', True)])

    def test_the_profile_says_whether_a_bde_reads_it_and_pages_the_merged_list(self):
        self.post(self.bde, self.bde_url, 'Asked for evenings')
        self.enroll()
        self.post(self.mentor, self.profile_url, 'Weak in algebra')
        self.assertTrue(self.get(self.mentor, self.profile_url).json()['shared_with_bde'])
        page = self.get(self.mentor, self.profile_url, {'page': 2, 'page_size': 1}).json()
        self.assertEqual(([row['body'] for row in page['notes']], page['count'], page['page']), (['Asked for evenings'], 2, 2))

    def test_a_student_without_an_enquiry_has_only_their_own_notes(self):
        imported = Student.objects.create(
            profile=account('EDP00901', role='STUDENT'), student_code='EDP00901', full_name='Omar', mentor=self.mentor,
            total_class_quota=10,
        )
        self.post(self.bde, self.bde_url, 'Asked for evenings')
        StudentNote.objects.create(student=imported, body='Imported remark', created_at=timezone.now())
        url = f'/api/students/{imported.pk}/notes/'
        self.assertEqual(self.read(self.mentor, url), [('Imported remark', False)])
        self.assertFalse(self.get(self.mentor, url).json()['shared_with_bde'])
