CREATE TABLE redrag.deployment_control (
    singleton boolean PRIMARY KEY DEFAULT true CHECK(singleton),
    draining boolean NOT NULL DEFAULT false
);
INSERT INTO redrag.deployment_control(singleton) VALUES (true);
