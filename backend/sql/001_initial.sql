CREATE SEQUENCE dbo.UnitNumbers AS bigint START WITH 1 INCREMENT BY 1;
GO
CREATE TABLE dbo.Tenants (
    TenantId uniqueidentifier NOT NULL PRIMARY KEY,
    Name nvarchar(160) NOT NULL,
    CreatedAt datetime2 NOT NULL DEFAULT SYSUTCDATETIME()
);
CREATE TABLE dbo.Sites (
    SiteId uniqueidentifier NOT NULL PRIMARY KEY,
    TenantId uniqueidentifier NOT NULL REFERENCES dbo.Tenants(TenantId),
    Name nvarchar(160) NOT NULL,
    Latitude float NOT NULL CHECK (Latitude BETWEEN -90 AND 90),
    Longitude float NOT NULL CHECK (Longitude BETWEEN -180 AND 180),
    CreatedAt datetime2 NOT NULL DEFAULT SYSUTCDATETIME(),
    CONSTRAINT UQ_Sites_TenantSite UNIQUE(TenantId, SiteId)
);
CREATE TABLE dbo.Users (
    UserId uniqueidentifier NOT NULL PRIMARY KEY,
    ObjectId uniqueidentifier NOT NULL UNIQUE,
    DisplayName nvarchar(160) NOT NULL,
    Role varchar(20) NOT NULL CHECK (Role IN ('PlatformAdmin','Operator')),
    IsEnabled bit NOT NULL DEFAULT 1,
    CreatedAt datetime2 NOT NULL DEFAULT SYSUTCDATETIME()
);
CREATE TABLE dbo.AccessAssignments (
    AccessId uniqueidentifier NOT NULL PRIMARY KEY,
    UserId uniqueidentifier NOT NULL REFERENCES dbo.Users(UserId),
    TenantId uniqueidentifier NOT NULL REFERENCES dbo.Tenants(TenantId),
    SiteId uniqueidentifier NULL,
    FOREIGN KEY(TenantId, SiteId) REFERENCES dbo.Sites(TenantId, SiteId)
);
CREATE INDEX IX_AccessAssignments_User ON dbo.AccessAssignments(UserId);
CREATE TABLE dbo.Devices (
    DeviceId uniqueidentifier NOT NULL PRIMARY KEY,
    UnitId varchar(40) NOT NULL UNIQUE,
    ManufacturerSerial nvarchar(100) NULL,
    FactoryMac varchar(17) NOT NULL UNIQUE,
    TenantId uniqueidentifier NULL,
    SiteId uniqueidentifier NULL,
    Position nvarchar(200) NOT NULL DEFAULT '',
    Version int NOT NULL DEFAULT 1,
    CreatedAt datetime2 NOT NULL DEFAULT SYSUTCDATETIME(),
    FOREIGN KEY(TenantId, SiteId) REFERENCES dbo.Sites(TenantId, SiteId),
    CONSTRAINT CK_DeviceAssignment CHECK (
        (TenantId IS NULL AND SiteId IS NULL) OR (TenantId IS NOT NULL AND SiteId IS NOT NULL)
    )
);
CREATE INDEX IX_Devices_Site ON dbo.Devices(TenantId, SiteId);
CREATE TABLE dbo.DeviceAssignments (
    AssignmentId uniqueidentifier NOT NULL PRIMARY KEY,
    DeviceId uniqueidentifier NOT NULL REFERENCES dbo.Devices(DeviceId),
    TenantId uniqueidentifier NOT NULL,
    SiteId uniqueidentifier NOT NULL,
    Position nvarchar(200) NOT NULL,
    StartedAt datetime2 NOT NULL DEFAULT SYSUTCDATETIME(),
    EndedAt datetime2 NULL,
    ActorId uniqueidentifier NOT NULL REFERENCES dbo.Users(UserId),
    FOREIGN KEY(TenantId, SiteId) REFERENCES dbo.Sites(TenantId, SiteId)
);
CREATE UNIQUE INDEX UX_ActiveAssignment ON dbo.DeviceAssignments(DeviceId) WHERE EndedAt IS NULL;
CREATE TABLE dbo.DeviceCredentials (
    CredentialId uniqueidentifier NOT NULL PRIMARY KEY,
    DeviceId uniqueidentifier NOT NULL REFERENCES dbo.Devices(DeviceId),
    SecretHash char(64) NOT NULL,
    CreatedAt datetime2 NOT NULL DEFAULT SYSUTCDATETIME(),
    RevokedAt datetime2 NULL
);
CREATE UNIQUE INDEX UX_ActiveCredential ON dbo.DeviceCredentials(DeviceId) WHERE RevokedAt IS NULL;
CREATE TABLE dbo.DeviceState (
    DeviceId uniqueidentifier NOT NULL PRIMARY KEY REFERENCES dbo.Devices(DeviceId),
    LastSeenAt datetime2 NULL,
    BootId uniqueidentifier NULL,
    FirmwareVersion nvarchar(80) NULL,
    AppliedVersion int NULL,
    ReportedMode varchar(20) NULL,
    OutputsJson nvarchar(1000) NULL CHECK (OutputsJson IS NULL OR ISJSON(OutputsJson)=1),
    FaultsJson nvarchar(max) NOT NULL DEFAULT '[]' CHECK (ISJSON(FaultsJson)=1)
);
CREATE TABLE dbo.Policies (
    SiteId uniqueidentifier NOT NULL PRIMARY KEY REFERENCES dbo.Sites(SiteId),
    Version int NOT NULL,
    Status varchar(20) NOT NULL DEFAULT 'DRAFT' CHECK (Status='DRAFT'),
    DocumentJson nvarchar(max) NOT NULL CHECK (ISJSON(DocumentJson)=1),
    UpdatedAt datetime2 NOT NULL DEFAULT SYSUTCDATETIME()
);
CREATE TABLE dbo.SiteState (
    SiteId uniqueidentifier NOT NULL PRIMARY KEY REFERENCES dbo.Sites(SiteId),
    SourceStatus varchar(20) NOT NULL DEFAULT 'NOT_FETCHED',
    LastAttemptAt datetime2 NULL,
    LastSuccessAt datetime2 NULL,
    ScheduledAt datetime2 NULL,
    AlertsJson nvarchar(max) NOT NULL DEFAULT '[]' CHECK (ISJSON(AlertsJson)=1),
    EvidenceBlob nvarchar(500) NULL,
    ErrorCode varchar(80) NULL,
    WarningDecision varchar(30) NOT NULL DEFAULT 'REVIEW_REQUIRED' CHECK (WarningDecision='REVIEW_REQUIRED')
);
CREATE TABLE dbo.NwsRuns (
    RunId uniqueidentifier NOT NULL PRIMARY KEY,
    SiteId uniqueidentifier NOT NULL REFERENCES dbo.Sites(SiteId),
    ScheduledAt datetime2 NOT NULL,
    StartedAt datetime2 NOT NULL DEFAULT SYSUTCDATETIME(),
    CompletedAt datetime2 NULL,
    Status varchar(20) NOT NULL,
    ErrorCode varchar(80) NULL,
    EvidenceBlob nvarchar(500) NULL,
    CONSTRAINT UQ_NwsRun UNIQUE(SiteId, ScheduledAt)
);
CREATE INDEX IX_NwsRuns_SiteTime ON dbo.NwsRuns(SiteId, ScheduledAt DESC);
CREATE TABLE dbo.AuditEvents (
    EventId uniqueidentifier NOT NULL PRIMARY KEY,
    OccurredAt datetime2 NOT NULL DEFAULT SYSUTCDATETIME(),
    ActorId uniqueidentifier NULL REFERENCES dbo.Users(UserId),
    TenantId uniqueidentifier NULL REFERENCES dbo.Tenants(TenantId),
    SiteId uniqueidentifier NULL REFERENCES dbo.Sites(SiteId),
    DeviceId uniqueidentifier NULL REFERENCES dbo.Devices(DeviceId),
    Action varchar(80) NOT NULL,
    DetailsJson nvarchar(max) NOT NULL CHECK (ISJSON(DetailsJson)=1)
);
CREATE INDEX IX_AuditEvents_Time ON dbo.AuditEvents(OccurredAt DESC);
CREATE INDEX IX_AuditEvents_Scope ON dbo.AuditEvents(TenantId, SiteId, OccurredAt DESC);
