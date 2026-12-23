def migrate(cr, version):
    # Capture amounts before the new computed total can be recomputed.
    cr.execute("""
        CREATE TEMP TABLE old_daily_loan_allocations ON COMMIT DROP AS
        SELECT id AS loan_id, company_id, journal_id, amount, move_id,
               create_uid, create_date, write_uid, write_date
          FROM daily_owner_loan_transaction
    """)
    cr.execute("ALTER TABLE daily_owner_loan_transaction ALTER COLUMN journal_id DROP NOT NULL")
