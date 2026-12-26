"""Only administrative data lives here, on Django's default database."""

from django.db import models


class SiteOptions(models.Model):
    registration_open = models.BooleanField(default=False)
    public_books = models.BooleanField(
        "Allow public book reading",
        default=False,
        help_text=(
            "Anyone can read all current and future books, including illustrations, "
            "without signing in. Original PDFs stay private. Clear this option to "
            "limit reading to reviewers and editors."
        ),
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "site options"
        verbose_name_plural = "site options"
        permissions = [
            ("review_lexicon", "Review lexicon entries"),
            ("edit_lexicon", "Edit lexicon entries"),
            ("run_pipeline", "Run lexicon processing pipelines"),
            ("query_lexicon", "Run read-only lexicon SQL queries"),
            ("view_processing", "View sanitized processing status"),
        ]

    def __str__(self):
        return "Site options"

    @classmethod
    def current(cls):
        return cls.objects.first() or cls(registration_open=False)
