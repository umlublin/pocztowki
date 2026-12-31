UPDATE wydanie
SET wydanie_numer = UPPER(
    SUBSTR(wydanie_numer, 1, INSTR(wydanie_numer, '-')) ||
    LTRIM(SUBSTR(wydanie_numer, INSTR(wydanie_numer, '-') + 1), '0')
)
WHERE wydanie_numer LIKE '%-%';