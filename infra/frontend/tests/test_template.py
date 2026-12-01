"""Policy-as-tests for the frontend stack: private bucket, CloudFront settings, SSM contract.

These run locally in milliseconds and fail before a bad change ever reaches AWS.
"""

from cfn import props, resources_of_type, template

# AWS-managed CloudFront policies (fixed IDs, the same in every account).
CACHING_OPTIMIZED = "658327ea-f89d-4fab-a63d-7e88639e58f6"
SECURITY_HEADERS = "67f7725c-6f97-4210-82d7-5512b31e9d03"


def behaviour() -> dict:
    return props("Distribution")["DistributionConfig"]["DefaultCacheBehavior"]


# ---------------------------------------------------------------- bucket


def test_bucket_is_never_public_and_encrypted():
    bucket = props("SiteBucket")
    assert all(bucket["PublicAccessBlockConfiguration"].values())
    assert len(bucket["PublicAccessBlockConfiguration"]) == 4
    assert bucket["OwnershipControls"]["Rules"] == [{"ObjectOwnership": "BucketOwnerEnforced"}]
    (rule,) = bucket["BucketEncryption"]["ServerSideEncryptionConfiguration"]
    assert rule["ServerSideEncryptionByDefault"]["SSEAlgorithm"] == "AES256"
    assert "WebsiteConfiguration" not in bucket  # served by CloudFront, not S3 website hosting


def test_only_our_distribution_may_read_and_only_objects():
    statements = props("SiteBucketPolicy")["PolicyDocument"]["Statement"]
    allows = [s for s in statements if s["Effect"] == "Allow"]
    assert allows == [
        {
            "Sid": "AllowCloudFrontRead",
            "Effect": "Allow",
            "Principal": {"Service": "cloudfront.amazonaws.com"},
            "Action": "s3:GetObject",  # no ListBucket, no writes
            "Resource": {"!Sub": "${SiteBucket.Arn}/*"},
            "Condition": {
                "StringEquals": {
                    "AWS:SourceArn": {
                        "!Sub": "arn:aws:cloudfront::${AWS::AccountId}:distribution/${Distribution}"
                    }
                }
            },
        }
    ]


def test_bucket_refuses_plain_http():
    (deny,) = [
        s for s in props("SiteBucketPolicy")["PolicyDocument"]["Statement"] if s["Effect"] == "Deny"
    ]
    assert deny["Action"] == "s3:*"
    assert deny["Condition"] == {"Bool": {"aws:SecureTransport": "false"}}


# ---------------------------------------------------------------- CloudFront


def test_cloudfront_signs_requests_to_s3_with_origin_access_control():
    oac = props("SiteOriginAccessControl")["OriginAccessControlConfig"]
    assert oac["OriginAccessControlOriginType"] == "s3"
    assert oac["SigningBehavior"] == "always"
    assert oac["SigningProtocol"] == "sigv4"

    (origin,) = props("Distribution")["DistributionConfig"]["Origins"]
    assert origin["DomainName"] == {"!GetAtt": "SiteBucket.RegionalDomainName"}
    assert origin["OriginAccessControlId"] == {"!GetAtt": "SiteOriginAccessControl.Id"}
    assert origin["S3OriginConfig"] == {"OriginAccessIdentity": ""}  # no legacy OAI


def test_viewers_get_https_only_and_read_only_methods():
    assert behaviour()["ViewerProtocolPolicy"] == "redirect-to-https"
    assert behaviour()["AllowedMethods"] == ["GET", "HEAD"]
    assert props("Distribution")["DistributionConfig"]["ViewerCertificate"] == {
        "CloudFrontDefaultCertificate": True
    }


def test_caching_follows_upload_headers_and_security_headers_are_added():
    assert behaviour()["CachePolicyId"] == CACHING_OPTIMIZED
    assert behaviour()["ResponseHeadersPolicyId"] == SECURITY_HEADERS
    assert behaviour()["Compress"] is True


def test_app_routes_are_rewritten_by_the_function_not_by_error_pages():
    config = props("Distribution")["DistributionConfig"]
    assert behaviour()["FunctionAssociations"] == [
        {
            "EventType": "viewer-request",
            "FunctionARN": {"!GetAtt": "SpaRewriteFunction.FunctionMetadata.FunctionARN"},
        }
    ]
    # An error-page rule would apply to the whole distribution and hide real 403/404s.
    assert "CustomErrorResponses" not in config
    function = props("SpaRewriteFunction")
    assert function["AutoPublish"] is True
    assert function["FunctionConfig"]["Runtime"] == "cloudfront-js-2.0"


def test_cost_settings():
    config = props("Distribution")["DistributionConfig"]
    assert config["PriceClass"] == "PriceClass_100"
    assert "Logging" not in config  # access logs would cost S3 storage
    assert "WebACLId" not in config  # WAF is paid


# ---------------------------------------------------------------- contract and hygiene


def test_publishes_site_url_and_bucket_name_to_ssm():
    names = {
        p["Properties"]["Name"]["!Sub"] for p in resources_of_type("AWS::SSM::Parameter").values()
    }
    assert names == {"/tessera/${Env}/frontend/url", "/tessera/${Env}/frontend/bucket-name"}
    assert props("SiteUrlParameter")["Value"] == {"!Sub": "https://${Distribution.DomainName}"}


def test_creates_no_iam_resources():
    assert not [r for r in template()["Resources"].values() if r["Type"].startswith("AWS::IAM::")]


def test_taggable_resources_are_tagged():
    for logical_id in ("SiteBucket", "Distribution"):
        tags = {t["Key"]: t["Value"] for t in props(logical_id)["Tags"]}
        assert tags == {"project": "tessera", "service": "frontend", "env": {"!Ref": "Env"}}
    for logical_id in resources_of_type("AWS::SSM::Parameter"):
        assert props(logical_id)["Tags"]["service"] == "frontend"
