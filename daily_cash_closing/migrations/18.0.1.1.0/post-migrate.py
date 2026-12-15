def migrate(cr, version):
    cr.execute("""
        INSERT INTO daily_owner_loan_line
            (loan_id, company_id, journal_id, amount, move_id,
             create_uid, create_date, write_uid, write_date)
        SELECT loan_id, company_id, journal_id, amount, move_id,
               create_uid, create_date, write_uid, write_date
          FROM old_daily_loan_allocations
    """)
    cr.execute("""
        UPDATE daily_owner_loan_transaction AS loan SET amount = old.amount
          FROM old_daily_loan_allocations AS old
         WHERE loan.id = old.loan_id AND loan.amount IS DISTINCT FROM old.amount
    """)
    cr.execute("ALTER TABLE daily_owner_loan_transaction DROP COLUMN IF EXISTS journal_id, DROP COLUMN IF EXISTS move_id")
