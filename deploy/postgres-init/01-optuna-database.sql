-- Optuna keeps its own tables (studies, trials, ...): give it a dedicated database so they
-- cannot collide with the application schema. Runs once, on first initialisation of pg-data.
CREATE DATABASE ragoptima_optuna;
