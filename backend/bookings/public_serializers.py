import unicodedata

from rest_framework import serializers

from .leads import InvalidLeadDetails, normalize_phone
from .models import PUBLIC_FORM_SOURCES, BookingType

# What the public booking pages offer (eduport-plus app/demo and app/exam).
CLASSES = [f'Class {grade}' for grade in range(5, 11)]
SYLLABI = {
    BookingType.DEMO: ['CBSE'],
    BookingType.DIAGNOSTIC: ['CBSE', 'IB', 'IGCSE', 'ICSE', 'Others'],
}
# The lead forms' classes: the landing page's form still offers 1st to 4th
# (the marketing server sends them as "Class 1" ... "Class 10").
LEAD_FORM_CLASSES = [f'Class {grade}' for grade in range(1, 11)]

# How many digits a mobile number has after each dial code the booking pages
# offer, from Google's libphonenumber (eduport-plus lib/countries.ts has the
# same). A dial code not listed keeps normalize_phone's general rule.
MOBILE_DIGITS = {
    '+1': (10,), '+44': (10,), '+49': (10, 11), '+61': (9,), '+91': (10,), '+358': (6, 7, 8, 9, 10),
    '+965': (8,), '+966': (9,), '+968': (8,), '+971': (9,), '+973': (8,), '+974': (8,),
}
# What a name is written with besides letters: "K. Rahul", "O'Brien" (also with
# a phone keyboard's curly apostrophe), "Al-Farsi", and the two joiners of
# Malayalam and other Indic spelling.
NAME_PUNCTUATION = " .'’-\u200c\u200d"


def person_name(value):
    """Refuse a name with anything but letters of any script (with their marks) and NAME_PUNCTUATION, or no letter."""
    kinds = [unicodedata.category(char)[0] for char in value if char not in NAME_PUNCTUATION]
    if 'L' not in kinds or not set(kinds) <= {'L', 'M'}:
        raise serializers.ValidationError('Use letters only, no numbers or symbols.')


class PhoneSerializer(serializers.Serializer):
    dial_code = serializers.CharField(max_length=5)
    number = serializers.CharField(max_length=30)


class BookingRequestSerializer(serializers.Serializer):
    """
    A booking as the marketing server sends it. There is no BDE field: the
    view reads only the ``ref`` token for attribution, and unknown fields
    (a forged ``bde_id``, say) are dropped. The view reads the page's
    ``student_timezone`` raw too: display only, it never refuses a booking
    (bookings.student_timezones). The names and the phone number's length
    follow the pages' own rules (eduport-plus lib/contact-details.ts).
    """
    date = serializers.DateField(input_formats=['%Y-%m-%d'])
    time = serializers.TimeField(input_formats=['%H:%M'])
    parent_name = serializers.CharField(max_length=255, validators=[person_name])
    phone = PhoneSerializer()
    student_name = serializers.CharField(max_length=255, validators=[person_name])
    school = serializers.CharField(max_length=255)
    student_class = serializers.ChoiceField(choices=CLASSES)
    syllabus = serializers.CharField(max_length=100)
    country = serializers.CharField(max_length=100, required=False, allow_blank=True, default='')
    # The slot as the parent saw it, in their own time zone.
    display_time = serializers.CharField(max_length=100, required=False, allow_blank=True, default='')

    def validate(self, data):
        if data['syllabus'] not in SYLLABI[self.context['booking_type']]:
            raise serializers.ValidationError({'syllabus': ['This syllabus is not offered for this booking.']})
        try:
            dial, national, _key = normalize_phone(data['phone']['dial_code'], data['phone']['number'])
        except InvalidLeadDetails as exc:
            raise serializers.ValidationError({exc.field: [exc.message]})
        if len(national) not in MOBILE_DIGITS.get(dial, (len(national),)):
            raise serializers.ValidationError({'phone': ['Enter a valid phone number for this country code.']})
        return data


class DemoInviteBookingSerializer(serializers.Serializer):
    """
    A Demo booked with an invitation, as the marketing server sends it: the
    invitation's token and the slot, nothing about the child or the parent
    -- the invitation names the lead (booking_service.create_invited_demo_booking).
    Unknown fields are dropped; the view reads the page's ``student_timezone``
    raw, as for a public booking.
    """
    token = serializers.CharField(max_length=64)
    date = serializers.DateField(input_formats=['%Y-%m-%d'])
    time = serializers.TimeField(input_formats=['%H:%M'])
    # The slot as the parent saw it, in their own time zone.
    display_time = serializers.CharField(max_length=100, required=False, allow_blank=True, default='')


def plain_text(value):
    """Refuse control characters (a typed name or a campaign tag never has one)."""
    if any(unicodedata.category(char) == 'Cc' for char in value):
        raise serializers.ValidationError('Use letters, digits and punctuation only.')


def _text(max_length, **kwargs):
    return serializers.CharField(max_length=max_length, validators=[plain_text], **kwargs)


class UtmSerializer(serializers.Serializer):
    """The utm_* parameters of the page the form was on, each optional (bookings.lead_intake.UTM_FIELDS)."""
    utm_source = _text(200, required=False, allow_blank=True, default='')
    utm_medium = _text(200, required=False, allow_blank=True, default='')
    utm_campaign = _text(200, required=False, allow_blank=True, default='')
    utm_content = _text(200, required=False, allow_blank=True, default='')
    utm_term = _text(200, required=False, allow_blank=True, default='')


class LeadFormSerializer(serializers.Serializer):
    """
    A lead form's submission as the marketing server sends it: the main
    website's demo form (WEBSITE) or the landing page's (LANDING_PAGE), the
    fields both forms require. There is no owner or BDE field -- a form's lead
    is nobody's until an administrator assigns it -- and unknown fields are
    dropped. Text is trimmed (DRF) and may hold no control character.
    """
    source = serializers.ChoiceField(choices=PUBLIC_FORM_SOURCES)
    parent_name = _text(255)
    phone = PhoneSerializer()
    student_name = _text(255)
    school = _text(255)
    grade = serializers.ChoiceField(choices=LEAD_FORM_CLASSES)
    syllabus = serializers.ChoiceField(choices=SYLLABI[BookingType.DIAGNOSTIC])
    country = _text(100, required=False, allow_blank=True, default='')
    utm = UtmSerializer(required=False)

    def validate(self, data):
        try:
            normalize_phone(data['phone']['dial_code'], data['phone']['number'])
        except InvalidLeadDetails as exc:
            raise serializers.ValidationError({exc.field: [exc.message]})
        return data
