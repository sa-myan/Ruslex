from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("accounts", "0002_query_permission")]
    operations = [
        migrations.AlterModelOptions(
            name="siteoptions",
            options={
                "verbose_name": "site options",
                "verbose_name_plural": "site options",
                "permissions": [
                    ("review_lexicon", "Review lexicon entries"),
                    ("edit_lexicon", "Edit lexicon entries"),
                    ("run_pipeline", "Run lexicon processing pipelines"),
                    ("query_lexicon", "Run read-only lexicon SQL queries"),
                    ("view_processing", "View sanitized processing status"),
                ],
            },
        )
    ]
