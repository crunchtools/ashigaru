# Ashigaru Desk intake, RT scrip "Custom action commit code" (Action: User Defined; the
# preparation code is `return 1;`). Install it on the Professional queue only, with the condition
# in rt-scrip-condition.pl. README.md, "RT intake", has the steps.
#
# POSTs the ticket to the Desk's /webhook/rt as JSON, signed with HMAC-SHA256 over the body in
# X-RT-Signature-256 (`sha256=<hex>`), the scheme GitHub's webhooks use. Only the ticket's fields
# travel, never its text. It never blocks or fails a ticket update: all of it runs in an eval, the
# request gives up after TIMEOUT seconds, and a failure is only a warning in RT's log. The Desk's
# sweep reads the queue back every hour, so a delivery lost here is picked up there.
#
# Settings, in RT_SiteConfig.pm (each has the default shown):
#   Set($AshigaruWebhookURL, 'https://ashigaru.crunchtools.com/webhook/rt');
#   Set($AshigaruWebhookSecretFile, '/opt/rt/etc/ashigaru-webhook-secret');
# The secret file holds one line, the same secret as the Desk's ASHIGARU_WEBHOOK_SECRET_RT; make it
# readable by RT's user alone.

my $URL         = RT->Config->Get('AshigaruWebhookURL') || 'https://ashigaru.crunchtools.com/webhook/rt';
my $SECRET_FILE = RT->Config->Get('AshigaruWebhookSecretFile') || '/opt/rt/etc/ashigaru-webhook-secret';
my $TIMEOUT     = 3;

my $ticket = $self->TicketObj;
eval {
    require Digest::SHA;
    require HTTP::Tiny;
    require JSON;

    open( my $held, '<', $SECRET_FILE ) or die "cannot read $SECRET_FILE: $!\n";
    my $secret = <$held>;
    close $held;
    $secret = '' unless defined $secret;
    $secret =~ s/^\s+|\s+$//g;
    die "$SECRET_FILE is empty\n" unless length $secret;

    my $type  = $self->TransactionObj->Type;
    my $event = $type eq 'Create' ? 'create' : $type eq 'Correspond' ? 'correspond' : 'status';
    my $utc   = sub { my $date = shift; $date->Unix > 0 ? $date->W3CDTF( Timezone => 'UTC' ) : undef };
    my $creator = $ticket->CreatorObj;
    my $body    = JSON->new->utf8->canonical->encode(
        {   event        => $event,
            transaction  => 0 + $self->TransactionObj->Id,
            id           => 0 + $ticket->Id,
            queue        => $ticket->QueueObj->Name,
            subject      => defined $ticket->Subject ? $ticket->Subject : '',
            status       => $ticket->Status,
            creator      => lc( $creator->EmailAddress || $creator->Name || '' ),
            requestors   => [ map {lc} $ticket->Requestors->MemberEmailAddresses ],
            created      => $utc->( $ticket->CreatedObj ),
            last_updated => $utc->( $ticket->LastUpdatedObj ),
        }
    );
    my $signature = 'sha256=' . Digest::SHA::hmac_sha256_hex( $body, $secret );
    my $response  = HTTP::Tiny->new( timeout => $TIMEOUT, agent => 'rt-ashigaru-scrip/1' )->post(
        $URL,
        {   headers => { 'Content-Type' => 'application/json', 'X-RT-Signature-256' => $signature },
            content => $body,
        }
    );
    die "HTTP $response->{status} $response->{reason}\n" unless $response->{success};
    1;
} or do {
    my $why = $@ || "unknown error\n";
    chomp $why;
    RT->Logger->warning( "Ashigaru webhook for ticket " . $ticket->Id . " not delivered: $why" );
};
return 1;
