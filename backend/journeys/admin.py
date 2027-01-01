from django.contrib import admin, messages
# Aliased: `from .serializers import *` below brings in DRF's ValidationError under the same name
from django.core.exceptions import ValidationError as ModelValidationError
from django.contrib.admin.options import TabularInline
from .models import *
from .serializers import *

# Register your models here.

# admin.site.register(Quest)
# admin.site.register(Journey)
# admin.site.register(SubmittedQuest)
admin.site.register(SubmittedJourney)


@admin.register(LockedQuest)
class LockedQuestAdmin(admin.ModelAdmin):
    list_display = ('name', 'unlock_price', 'type', 'estimated_time', 'difficulty')
    list_display_links = ('name',)
    list_editable = ('unlock_price',)
    search_fields = ('name', 'description', 'instructions', 'tags__name')
    list_filter = ('type',)
    ordering = ('name',)
    fieldsets = (
        ('Shop pricing', {
            'fields': ('name', 'unlock_price'),
            'description': 'These quests appear in the coin shop until purchased. '
                           'Edit a quest here to update its shop details.',
        }),
        ('Quest content', {
            'fields': ('description', 'instructions', 'explanation', 'survey_question'),
        }),
        ('Classification', {
            'fields': ('type', 'tags', 'estimated_time', 'difficulty'),
        }),
        ('Media and numeric response', {
            'fields': ('media', 'video', 'numeric_description', 'numeric_unit'),
        }),
    )

# Details a published quest keeps from the submitted one. Leaving any out (e.g. difficulty)
# made the published quest incomplete; completing a quest with no difficulty raises (#203)
PUBLISHED_QUEST_FIELDS = ('name', 'description', 'media', 'survey_question', 'estimated_time', 'difficulty',
                          'numeric_description', 'numeric_unit', 'instructions', 'explanation')


@admin.register(SubmittedQuest)
class SubmittedQuestAdmin(admin.ModelAdmin):
    list_display = ('name', 'description', 'journey', 'order',
                    'media', 'survey_question', 'estimated_time', 'difficulty', 'approved', 'for_main', 'email', 'user_name')
    list_filter = ('approved', )
    readonly_fields = ('for_main', )
    search_fields = ('name', 'description', 'email', 'user_name')

    ordering = ('name', )
    actions = ('publish_submitted_quests', )

    def publish_submitted_quests(self, request, queryset):
        """ Copy the selected approved quests into the main Quest list, which every user sees.
        Only `approved` is required: for_main is always False for new quests and can't be
        edited here, so requiring it meant nothing was ever published (#203). """
        published, not_approved, already_published, invalid = [], [], [], []
        for submitted_quest in queryset:
            if not submitted_quest.approved:
                not_approved.append(submitted_quest.name)
                continue
            # Quest names aren't unique, so match on the name to avoid publishing it twice
            if Quest.objects.filter(name=submitted_quest.name).exists():
                already_published.append(submitted_quest.name)
                continue
            quest = Quest(**{field: getattr(submitted_quest, field) for field in PUBLISHED_QUEST_FIELDS})
            try:
                quest.full_clean()
            except ModelValidationError:
                invalid.append(submitted_quest.name or f"#{submitted_quest.id}")
                continue
            quest.save()
            published.append(submitted_quest.name)

        def report(level, names, text):
            if names:
                noun = "quest" if len(names) == 1 else "quests"
                self.message_user(request, text.format(count=len(names), noun=noun, names=", ".join(names)), level)

        report(messages.SUCCESS, published, "Published {count} {noun}: {names}.")
        report(messages.WARNING, not_approved,
               "Skipped {count} {noun} that " + ("isn't" if len(not_approved) == 1 else "aren't")
               + " approved: {names}.")
        report(messages.WARNING, already_published, "Skipped {count} {noun} already in the main list: {names}.")
        report(messages.ERROR, invalid, "Couldn't publish {count} {noun} with missing details: {names}.")

    publish_submitted_quests.short_description = "Publish selected submitted quests if approved"


@admin.register(Quest)
class QuestModel(admin.ModelAdmin):
    list_display = ('name', 'description')


class JourneyQuestsInline(TabularInline):
    model = JourneyQuests
    extra = 1


@admin.register(Journey)
class JourneyModel(admin.ModelAdmin):
    list_display = ('name', 'description', 'tag_list')
    inlines = (JourneyQuestsInline,)
    exclude = ('id',)

    # This function minimizes queries for fetching tags
    def get_queryset(self, request):
        return super().get_queryset(request).prefetch_related('tags')

    # This function allows the tags of a journey to be displayed
    # on the journey admin view page
    def tag_list(self, obj):
        return u", ".join(tag.name for tag in obj.tags.all())
