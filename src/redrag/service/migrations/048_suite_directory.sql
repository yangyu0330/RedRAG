-- A disposable projection for browsing only. Authorization, judging and document
-- identity use the committed versioned pages. Never copy fragment IDs or tokens.
CREATE TABLE redrag.suite_directory (
    project_id text NOT NULL,
    device_id text NOT NULL,
    doc text NOT NULL,
    version text NOT NULL,
    category text NOT NULL,
    fragments int NOT NULL CHECK (fragments BETWEEN 1 AND 1024),
    bucket int NOT NULL CHECK (bucket BETWEEN 0 AND 127),
    generation bigint NOT NULL,
    change_kind text NOT NULL CHECK (change_kind IN ('same','added','parts','group','both')),
    PRIMARY KEY (project_id, device_id, doc, version),
    FOREIGN KEY (project_id, device_id) REFERENCES redrag.suite_inventory ON DELETE CASCADE
);

-- Older installations may have an interrupted upload. Project only the active
-- manifest, leaving the original pages and resume state untouched.
INSERT INTO redrag.suite_directory
    (project_id,device_id,doc,version,category,fragments,bucket,generation,change_kind)
SELECT p.project_id, p.device_id, item->>0, item->>1, item->>2,
       (SELECT count(*) FROM jsonb_object_keys(item->3)), p.bucket, 0, 'same'
FROM redrag.suite_pages p
JOIN redrag.suite_inventory h USING(project_id,device_id)
CROSS JOIN LATERAL jsonb_array_elements(p.items) item
WHERE p.checksum=h.manifest->>p.bucket::text;

CREATE INDEX suite_directory_group ON redrag.suite_directory(project_id,device_id,category,doc,version);
CREATE INDEX suite_directory_recent ON redrag.suite_directory(project_id,device_id,generation,doc,version)
    WHERE change_kind<>'same';
